"""Bounded scheduled captures for explicitly enrolled outreach tasks."""

from io import StringIO
from datetime import timedelta
import logging

from django.core.management import call_command
from django.core.management.base import CommandError

from .management.commands.capture_outreach_cycle_samples import OutreachCycleCaptureFailed, OutreachCycleRateLimited
from .models import OutreachCycleSnapshot, OutreachTask
from .outreach_cycle_storage import _expected_kind, _local_date, _scope, _start, completed_window, window_rows


logger = logging.getLogger(__name__)
KEY = "saas-collab:outreach-cycle:v1:"


def pilot_entries(value):
    if not value.strip():
        return ()
    entries = []
    for item in value.split(","):
        parts = item.strip().split(":")
        if len(parts) != 3 or any(not part.isascii() or not part.isdecimal() or len(part) > 18 for part in parts):
            raise ValueError("Expected tenant:task:actor")
        entry = tuple(map(int, parts))
        if min(entry) < 1:
            raise ValueError("Expected positive tenant, task, and actor IDs")
        entries.append(entry)
    if len(entries) > 20 or len({entry[:2] for entry in entries}) != len(entries):
        raise ValueError("Expected at most 20 distinct task enrollments")
    return tuple(entries)


def _due(task, now, *, pending_daily=False):
    start = _start(task, pending_daily=pending_daily)
    kind = _expected_kind(task, now, pending_daily=pending_daily)
    if start is None or kind not in {"periodic", "final", "pending_day"} or not task.external_product_id:
        return False
    scope = _scope(task)
    rows = OutreachCycleSnapshot.objects.filter(
        tenant_id=scope.tenant_id, task_id=scope.task_id, store_id=scope.store_id, product_id=scope.product_id,
    )
    if not pending_daily and not rows.filter(kind="baseline", business_date=_local_date(start), captured_at__lte=start).exists():
        return False
    captured = rows.filter(kind=kind, cycle_started_at=start, business_date=_local_date(now), captured_at__gte=start)
    if kind == "final":
        captured = captured.filter(captured_at__gte=task.finalized_at)
    return not captured.exists()


def _due_completed_window(task, now):
    closed = completed_window(task, now)
    if closed is None or not task.external_product_id:
        return False
    start, end, kind = closed
    if kind == "window_final" and _local_date(end) != _local_date(now):
        return False
    if kind == "review" and now >= end + timedelta(days=8):
        return False
    return not window_rows(task, start, end).filter(kind=kind).exists()


def run_one_due_capture(entries, *, redis_client, now, use_completed_window=False, pending_daily=False):
    if use_completed_window and pending_daily:
        raise ValueError("Choose one outreach capture mode")
    if redis_client.exists(KEY + "cooldown"):
        return {"status": "cooldown"}
    # The shared lock spans all enrolled shops, including concurrent beat deliveries.
    lock = redis_client.lock(KEY + "collector", timeout=360, blocking_timeout=0)
    if not lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        if redis_client.exists(KEY + "cooldown"):
            return {"status": "cooldown"}
        for tenant_id, task_id, actor_id in entries:
            task = OutreachTask.objects.filter(
                pk=task_id, tenant_id=tenant_id, is_deleted=False, store__platform__platform_type="tiktok",
            ).first()
            failure_key = f"{KEY}failure:{tenant_id}:{task_id}"
            if task is None or redis_client.exists(failure_key):
                continue
            if use_completed_window:
                due = _due_completed_window(task, now)
            else:
                due = _due(task, now, pending_daily=True) if pending_daily else _due(task, now)
            if not due:
                continue
            try:
                call_command("capture_outreach_cycle_samples", tenant_id=tenant_id, task_id=task_id,
                             actor_id=actor_id, commit=True, stdout=StringIO(),
                             **({"capture_completed_window": True} if use_completed_window else {}),
                             **({"pending_daily": True} if pending_daily else {}))
            except OutreachCycleRateLimited as exc:
                redis_client.set(KEY + "cooldown", "1", ex=exc.retry_after)
                return {"status": "rate_limited", "task_id": task_id, "retry_after": exc.retry_after}
            except CommandError as exc:
                logger.warning("Outreach cycle capture rejected for tenant %s task %s", tenant_id, task_id)
                redis_client.set(failure_key, "1", ex=86400 if use_completed_window else 1800)
                result = {"status": "rejected", "task_id": task_id}
                if isinstance(exc, OutreachCycleCaptureFailed):
                    result.update(reason=exc.reason, platform_code=exc.platform_code, http_status=exc.http_status)
                return result
            return {"status": "processed", "task_id": task_id}
        return {"status": "no_due_capture"}
    finally:
        if lock.owned():
            lock.release()
