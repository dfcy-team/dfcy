from datetime import timedelta

import pytest
from django.db import DatabaseError
from django.utils import timezone

from apps.integrations.adapters import MockPlatformAdapter
from apps.integrations.models import SyncCursor, SyncJob, SyncRun
from apps.integrations.sync_services import run_sync_job
from tests.test_mock_sync_isolation import context

pytestmark = pytest.mark.django_db


class SalesLockAdapter(MockPlatformAdapter):
    def __init__(self, code):
        self.code = code
        self.calls = []

    def fetch_page(self, sync_job, cursor_value=None):
        self.calls.append(cursor_value)
        raise DatabaseError(self.code, "synthetic lock contention")


@pytest.mark.parametrize("code", [1205, 1213])
def test_sales_lock_contention_queues_same_run_without_advancing_cursor(context, code):
    _, job = context
    job.resource_type = "sales_order"
    job.save(update_fields=["resource_type"])
    cursor, _ = SyncCursor.objects.get_or_create(sync_job=job, defaults={"tenant": job.tenant, "cursor_value": ""})
    cursor.cursor_value = ""
    cursor.save(update_fields=["cursor_value"])
    adapter = SalesLockAdapter(code)

    run, created = run_sync_job(job, adapter=adapter, idempotency_key=f"sales-lock-{code}")

    run.refresh_from_db()
    job.refresh_from_db()
    cursor.refresh_from_db()
    budget = run.masked_log["runtime_budget"]
    assert created and run.status == SyncRun.Status.QUEUED
    assert run.error_code == "SALES_LOCK_WAIT"
    assert run.masked_error_message and "lock contention" not in run.masked_error_message
    assert run.failed_count == 0 and not run.finished_at
    assert job.status == SyncJob.Status.IDLE and not job.lock_token
    assert cursor.cursor_value == ""
    assert adapter.calls == [""]
    assert budget["wait_reason"] == "sales_database_lock"
    assert budget.get("last_page_committed_at") is None
    assert "sales_lock_first_seen_at" in budget
    assert 60 <= (timezone.datetime.fromisoformat(budget["ready_at"]) - timezone.now()).total_seconds() <= 120


def test_sales_lock_wait_preserves_first_seen_then_fails_at_24_hour_boundary(context):
    _, job = context
    job.resource_type = "sales_order"
    job.save(update_fields=["resource_type"])
    now = timezone.now()
    adapter = SalesLockAdapter(1205)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("apps.integrations.sync_services.timezone.now", lambda: now)
        run, _ = run_sync_job(job, adapter=adapter, idempotency_key="sales-lock-boundary")
    cursor, _ = SyncCursor.objects.get_or_create(sync_job=job, defaults={"cursor_value": ""})
    cursor.cursor_value = "sales-cursor"
    cursor.save(update_fields=["cursor_value"])
    first_seen = (now - timedelta(hours=23, minutes=58)).isoformat()
    run.masked_log["runtime_budget"]["sales_lock_first_seen_at"] = first_seen
    run.save(update_fields=["masked_log"])

    # A lock with <= 120 seconds remaining is yielded for only that remainder.
    later = now
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("apps.integrations.sync_services.timezone.now", lambda: later)
        resumed, _ = run_sync_job(job, adapter=SalesLockAdapter(1213), idempotency_key="sales-lock-boundary", resume_sequence=1)
    resumed.refresh_from_db()
    budget = resumed.masked_log["runtime_budget"]
    assert resumed.status == SyncRun.Status.QUEUED
    assert budget["sales_lock_first_seen_at"] == first_seen
    assert 60 <= (timezone.datetime.fromisoformat(budget["ready_at"]) - later).total_seconds() <= 120

    expired_at = now + timedelta(minutes=2)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("apps.integrations.sync_services.timezone.now", lambda: expired_at)
        failed, _ = run_sync_job(job, adapter=SalesLockAdapter(1205), idempotency_key="sales-lock-boundary", resume_sequence=budget["sequence"])
    failed.refresh_from_db()
    job.refresh_from_db()
    cursor.refresh_from_db()
    assert failed.status == SyncRun.Status.FAILED
    assert failed.error_code == "SALES_LOCK_WAIT_TIMEOUT"
    assert failed.failed_count == 1 and not job.lock_token
    assert cursor.cursor_value == "sales-cursor"
