from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from .models import OutreachCycleSentEvidence, OutreachCycleSnapshot, OutreachTask
from .outreach_cycle_metrics import ApplicationEvidence, CycleScope, SampleCapture, capture_dates, summarize_cycle


BUSINESS_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _local_date(value):
    return value.astimezone(BUSINESS_TIMEZONE).date()


def _start(task):
    return task.outreach_at or task.started_at


def _scope(task):
    return CycleScope(task.tenant_id, task.pk, task.store_id, task.external_product_id)


def _digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _expected_kind(task, moment):
    if task.status == OutreachTask.Status.CANCELLED:
        return None
    start = _start(task)
    end = task.finalized_at
    observed = _local_date(moment)
    if start is None:
        return "baseline" if task.status == OutreachTask.Status.PENDING else None
    if end is not None and end < start:
        return None
    if moment <= start and observed == _local_date(start):
        return "baseline"
    if end is not None and moment >= end and observed == _local_date(end):
        return "final"
    age = (observed - _local_date(start)).days
    if moment > start and age > 0 and age % 7 == 0 and (end is None or observed < _local_date(end)):
        return "periodic"
    return None


@transaction.atomic
def store_capture(capture, *, captured_at, cycle_started_at):
    """Accept only complete captures observed in the current task scope."""
    if not capture.complete or not isinstance(captured_at, datetime) or timezone.is_naive(captured_at):
        raise ValueError("Incomplete or invalid sample capture")
    if capture.business_date != _local_date(captured_at) or captured_at > timezone.now():
        raise ValueError("Invalid observation time")
    scope = capture.scope
    task = OutreachTask.objects.select_for_update().get(pk=scope.task_id, tenant_id=scope.tenant_id, is_deleted=False)
    if _scope(task) != scope or _start(task) != cycle_started_at:
        raise ValueError("Task scope changed while collecting evidence")
    kind = _expected_kind(task, captured_at)
    if not kind:
        raise ValueError("Sample capture is outside a scheduled observation")
    rows = [[_digest(row.application_id), _digest(row.creator_open_id), row.approved] for row in capture.applications]
    return OutreachCycleSnapshot.objects.get_or_create(
        tenant_id=scope.tenant_id, task=task, store_id=scope.store_id, product_id=scope.product_id,
        cycle_started_at=cycle_started_at or captured_at, business_date=capture.business_date, kind=kind,
        defaults={"captured_at": captured_at, "applications": rows},
    )


def outreach_cycle_detail(task, *, through=None):
    through = through if through is not None else timezone.localdate(timezone=BUSINESS_TIMEZONE)
    start = _start(task)
    end = task.finalized_at
    if start is None or (end is not None and end < start):
        return None
    scope = _scope(task)
    started_on = _local_date(start)
    ended_on = _local_date(end) if end is not None else None
    required = capture_dates(started_on, ended_on, through=through)
    rows = OutreachCycleSnapshot.objects.filter(
        tenant_id=scope.tenant_id, task_id=scope.task_id, store_id=scope.store_id,
        product_id=scope.product_id,
    )
    baseline = None
    captures = []
    coverage_end = end if ended_on is not None and ended_on <= through else None
    baseline_row = rows.filter(kind="baseline", business_date=started_on, captured_at__lte=start).order_by("-captured_at").first()
    if baseline_row is not None:
        baseline = SampleCapture(scope, started_on, True, tuple(ApplicationEvidence(*item) for item in baseline_row.applications))
    for row in rows.filter(cycle_started_at=start).exclude(kind="baseline").order_by("business_date", "captured_at"):
        if row.kind != _expected_kind(task, row.captured_at) or row.business_date != _local_date(row.captured_at):
            continue
        if row.business_date in required:
            captures.append(SampleCapture(scope, row.business_date, True, tuple(ApplicationEvidence(*item) for item in row.applications)))
            if end is None or ended_on > through:
                coverage_end = row.captured_at
    sent = None
    if coverage_end is not None:
        sent = OutreachCycleSentEvidence.objects.filter(
            tenant_id=scope.tenant_id, task_id=scope.task_id, store_id=scope.store_id,
            product_id=scope.product_id, cycle_started_at=start, coverage_ends_at=coverage_end,
        ).first()
    summary = summarize_cycle(scope=scope, started_on=started_on, baseline=baseline, captures=captures,
                              required_dates=required, invited_creators=sent.creator_digests if sent else None)
    for key in ("creator_response_rate", "sample_approval_rate", "outreach_conversion_rate"):
        if summary[key] is not None:
            summary[key] = f"{summary[key]:.2f}%"
    return {**summary, "start_date": started_on, "end_date": ended_on, "required_capture_dates": required,
            "sent_source_channels": sent.source_channels if sent else [], "sent_coverage_ends_at": coverage_end}
