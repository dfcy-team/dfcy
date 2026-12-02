"""Create bounded monthly affiliate history outboxes without touching daily jobs."""
import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.history_schedule import BEIJING
from apps.integrations.history_sync import create_history_batch, history_validation_job, scoped_jobs
from apps.integrations.history_tiktok_collection import tiktok_day_scopes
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


def _uncovered(job, start, end, now):
    completed = {}
    qs = HistorySyncSegment.objects.filter(
        batch__tenant_id=job.tenant_id, sync_job=job, status="success",
        batch__start_date__lte=end, batch__end_date__gte=start,
    ).values_list("scope", flat=True)
    for scope in qs.iterator():
        identity = scope.get("tiktok_day_history") or {}
        completed.setdefault(identity.get("day"), []).append(scope)
    return [scope for scope in tiktok_day_scopes(job, start, end, now)
            if scope not in completed.get(scope["tiktok_day_history"]["day"], ())]


@transaction.atomic
def _schedule_one(actor, candidate, key, start, end, now):
    SyncJob.objects.select_for_update().get(pk=candidate.pk, tenant_id=actor.tenant_id)
    job = _eligible_jobs(actor).get(pk=candidate.pk)
    previous = HistorySyncBatch.objects.filter(tenant_id=actor.tenant_id, idempotency_key=key).first()
    if previous:
        return {"status": "existing", "batch_id": previous.pk, "batch_status": previous.status}
    scopes = _uncovered(job, start, end, now)
    if not scopes:
        return {"status": "already_covered", "missing_days": 0}
    batch = create_history_batch(actor, {
        "job_ids": [job.pk], "name": f"TikTok 联盟订单月度补采 {start:%Y-%m} · {job.store_authorization.store.code}",
        "idempotency_key": key, "start_date": str(start), "end_date": str(end), "execution_policy": POLICY,
    })
    segments = list(batch.segments.order_by("sequence"))
    expected = list(tiktok_day_scopes(job, start, end, now))
    if len(segments) != len(expected) or any(
        s.sync_job_id != job.pk or s.status != "pending" or s.scope != scope for s, scope in zip(segments, expected)
    ):
        raise ValidationError("Monthly history scope did not match the registered day partition.")
    already_covered = [segment.pk for segment in segments if segment.scope not in scopes]
    if len(already_covered) != len(expected) - len(scopes):
        raise ValidationError("Monthly history day coverage did not reconcile.")
    # The standard dispatcher never sees completed dates as pending: both operations commit together.
    if batch.segments.filter(pk__in=already_covered, status="pending").update(status="superseded") != len(already_covered):
        raise ValidationError("Previously covered history days did not reconcile.")
    return {"status": "scheduled", "batch_id": batch.pk, "pending_days": len(scopes),
            "missing_days": len(scopes), "covered_days": len(already_covered)}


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
            key = f"tk-affiliate-month-v1:{start:%Y-%m}:{job.pk}"
            previous = HistorySyncBatch.objects.filter(tenant_id=actor.tenant_id, idempotency_key=key).first()
            if previous:
                row.update(status="existing", batch_id=previous.pk, batch_status=previous.status)
                continue
            try:
                scopes = _uncovered(job, start, end, now)
                row.update(missing_days=len(scopes), covered_days=(end - start).days + 1 - len(scopes))
                if not scopes:
                    row["status"] = "already_covered"
                    continue
                has_active = HistorySyncSegment.objects.filter(
                    batch__tenant_id=actor.tenant_id, sync_job_id=job.pk, batch__status__in=("running", "paused"),
                ).exclude(status__in=("success", "superseded")).exists()
                if has_active:
                    row["status"] = "existing_history_pending"
                    continue
                if not opts["apply"]:
                    validate_manual_sync_job(history_validation_job(job, HistorySyncSegment(scope=scopes[0])), live_only=True)
                    row["status"] = "ready"
                    continue
                row.update(_schedule_one(actor, job, key, start, end, now))
            except (PermissionDenied, ValidationError, ValueError, KeyError, SyncJob.DoesNotExist):
                row["status"] = "source_or_history_validation_blocked"
        self.stdout.write(json.dumps({"mode": "apply" if opts["apply"] else "preview", "start_date": str(start),
                                      "end_date": str(end), "execution_policy": POLICY, "shops": rows}, sort_keys=True))
