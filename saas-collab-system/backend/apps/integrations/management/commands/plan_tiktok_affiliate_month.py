"""Recheck a full historical affiliate month without touching daily jobs."""
import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.history_schedule import BEIJING
from apps.integrations.history_sync import (affiliate_history_day_groups, _affiliate_history_window,
    create_history_batch, history_validation_job, scoped_jobs)
from apps.integrations.models import HistorySyncBatch, HistorySyncSegment, SyncJob
from apps.integrations.sync_services import validate_manual_sync_job
from apps.permissions.services import check_user_permission, get_permission_data_scopes

PERMISSIONS = ("integrations.history.manage", "integrations.run_live_readonly")
POLICY = {"mode": "night", "timezone": "Asia/Shanghai", "start_time": "20:00", "end_time": "02:00"}


def target_month(today):
    previous = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    end = previous - timedelta(days=1)
    return end.replace(day=1), end


def _eligible_jobs(actor):
    return scoped_jobs(actor, PERMISSIONS).filter(
        integration_config__platform="tiktok", resource_type="affiliate_order", is_enabled=True,
        ads_mapping__isnull=True, store_authorization__status="active",
        store_authorization__store__tenant_id=actor.tenant_id, store_authorization__store__status="active",
        integration_config__tenant_id=actor.tenant_id, store_authorization__tenant_id=actor.tenant_id,
    ).exclude(status="disabled")


def _pending_history(job):
    return HistorySyncSegment.objects.filter(
        batch__tenant_id=job.tenant_id, sync_job_id=job.pk, batch__status__in=("running", "paused"),
    ).exclude(status__in=("success", "superseded")).exists()


def _monthly_scopes(job, start, end, now):
    store = job.store_authorization.store
    approved = _affiliate_history_window(job)
    if not approved or approved["start_date"] > start.isoformat() or approved["end_date"] < end.isoformat():
        raise ValidationError("Monthly refresh requires an explicit approved full-month history window.")
    groups = affiliate_history_day_groups(start, end, 7, approved)
    zone = ZoneInfo(store.timezone)
    scopes = []
    for days in groups:
        lo = datetime.combine(days[0], time.min, zone).astimezone(UTC)
        hi = datetime.combine(days[-1] + timedelta(days=1), time.min, zone).astimezone(UTC) - timedelta(seconds=1)
        scope = {"time_from": int(lo.timestamp()), "time_to": int(hi.timestamp()), "time_basis": "store_local_day",
                 "page_size": 50, "_tiktok_history_policy": "local_day_v1", "store_id": store.pk,
                 "store_timezone": store.timezone, "local_dates": [d.isoformat() for d in days],
                 "history_only_window": approved}
        segment = HistorySyncSegment(scope=scope, sync_job=job)
        candidate = history_validation_job(job, segment)
        candidate._history_plan_initializing = True
        validate_manual_sync_job(candidate, live_only=True)
        scopes.append(scope)
    return scopes


@transaction.atomic
def _schedule_one(actor, candidate, key, start, end, now):
    SyncJob.objects.select_for_update().get(pk=candidate.pk, tenant_id=actor.tenant_id)
    job = _eligible_jobs(actor).get(pk=candidate.pk)
    previous = HistorySyncBatch.objects.filter(tenant_id=actor.tenant_id, idempotency_key=key).first()
    if previous:
        return {"status": "existing", "batch_id": previous.pk, "batch_status": previous.status}
    if _pending_history(job):
        return {"status": "existing_history_pending"}
    batch = create_history_batch(actor, {
        "job_ids": [job.pk], "name": f"TikTok 联盟订单隔月复查 {start:%Y-%m} · {job.store_authorization.store.code}",
        "idempotency_key": key, "start_date": str(start), "end_date": str(end), "execution_policy": POLICY,
    })
    segments = list(batch.segments.order_by("sequence"))
    flattened = [day for segment in segments for day in (segment.scope or {}).get("local_dates", [])]
    expected_days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    if (flattened != expected_days or any(s.sync_job_id != job.pk or s.status != "pending"
            or not 1 <= len((s.scope or {}).get("local_dates", [])) <= 7
            or (s.scope or {}).get("store_id") != job.store_authorization.store_id
            or (s.scope or {}).get("store_timezone") != job.store_authorization.store.timezone
            or not (s.scope or {}).get("_frozen_adapter_plan") for s in segments)):
        raise ValidationError("Monthly history scope did not match the registered day partition.")
    return {"status": "scheduled", "batch_id": batch.pk, "pending_days": len(expected_days)}


class Command(BaseCommand):
    help = "Plan the second previous full month of TikTok affiliate orders; default is read-only."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        now = timezone.now()
        today = now.astimezone(BEIJING).date()
        if opts["apply"] and today.day > 7:
            raise CommandError("Monthly batches may only be created during the first seven Beijing calendar days.")
        actor = get_user_model().objects.filter(pk=opts["actor_id"], tenant_id=opts["tenant_id"],
                                               user_type="internal", is_active=True).first()
        if not actor or not all(check_user_permission(actor, code) and get_permission_data_scopes(actor, code)
                                for code in PERMISSIONS):
            raise CommandError("The configured actor has no monthly history authority.")
        start, end = target_month(today)
        jobs = _eligible_jobs(actor).order_by("pk")
        job_list = list(jobs[:101])
        if len(job_list) > 100:
            raise CommandError("Monthly planning exceeds the maximum number of shops.")
        frequency = {}
        for job in job_list:
            pk = job.store_authorization.store_id
            frequency[pk] = frequency.get(pk, 0) + 1
        rows = []
        for job in job_list:
            store = job.store_authorization.store
            row = {"store": store.code, "job_id": job.pk}
            rows.append(row)
            if frequency[store.pk] != 1:
                row["status"] = "ambiguous_enabled_jobs"
                continue
            # Old missing-only batches cannot certify a complete recheck.
            key = f"tk-affiliate-refresh-v2:{start:%Y-%m}:{store.pk}"
            previous = HistorySyncBatch.objects.filter(tenant_id=actor.tenant_id, idempotency_key=key).first()
            if previous:
                row.update(status="existing", batch_id=previous.pk, batch_status=previous.status)
                continue
            try:
                row["target_days"] = (end - start).days + 1
                if _pending_history(job):
                    row["status"] = "existing_history_pending"
                    continue
                if not opts["apply"]:
                    _monthly_scopes(job, start, end, now)
                    row["status"] = "ready"
                    continue
                row.update(_schedule_one(actor, job, key, start, end, now))
            except (PermissionDenied, ValidationError, ValueError, KeyError, SyncJob.DoesNotExist):
                row["status"] = "source_or_history_validation_blocked"
        self.stdout.write(json.dumps({"mode": "apply" if opts["apply"] else "preview", "start_date": str(start),
                                      "end_date": str(end), "execution_policy": POLICY, "strategy": "full_month_refresh",
                                      "shops": rows}, sort_keys=True))
