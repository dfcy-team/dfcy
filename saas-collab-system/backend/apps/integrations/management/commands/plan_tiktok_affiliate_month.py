"""Create bounded monthly affiliate history outboxes without touching daily jobs."""
import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.history_schedule import BEIJING
from apps.integrations.history_sync import create_history_batch, history_validation_job, missing_affiliate_day_scopes, scoped_jobs
from apps.integrations.models import HistorySyncBatch, HistorySyncSegment
from apps.integrations.sync_services import validate_manual_sync_job
from apps.permissions.services import check_user_permission, get_permission_data_scopes

PERMISSIONS = ("integrations.history.manage", "integrations.run_live_readonly")
POLICY = {"mode": "night", "timezone": "Asia/Shanghai", "start_time": "20:00", "end_time": "02:00"}


def target_month(today):
    previous = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    end = previous - timedelta(days=1)
    return end.replace(day=1), end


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
        jobs = scoped_jobs(actor, PERMISSIONS).filter(
            integration_config__platform="tiktok", resource_type="affiliate_order", is_enabled=True,
            ads_mapping__isnull=True, store_authorization__status="active",
            store_authorization__store__tenant_id=actor.tenant_id, store_authorization__store__status="active",
            integration_config__tenant_id=actor.tenant_id, store_authorization__tenant_id=actor.tenant_id,
        ).exclude(status="disabled").order_by("pk")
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
                scopes = missing_affiliate_day_scopes(job, start, end, now)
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
                batch = create_history_batch(actor, {
                    "job_ids": [job.pk], "name": f"TikTok 联盟订单月度补采 {start:%Y-%m} · {store.code}",
                    "idempotency_key": key, "start_date": str(start), "end_date": str(end),
                    "execution_policy": POLICY,
                }, skip_completed_affiliate_days=True)
                if batch is None:
                    row["status"] = "already_covered"
                else:
                    row.update(status="scheduled", batch_id=batch.pk, pending_days=batch.segments.count())
            except (PermissionDenied, ValidationError, ValueError, KeyError):
                row["status"] = "source_or_history_validation_blocked"
        self.stdout.write(json.dumps({"mode": "apply" if opts["apply"] else "preview", "start_date": str(start),
                                      "end_date": str(end), "execution_policy": POLICY, "shops": rows}, sort_keys=True))
