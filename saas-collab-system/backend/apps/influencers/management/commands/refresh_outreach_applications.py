"""One shop/product per invocation. Publish verified daily counts, never raw identities."""
import hashlib
from collections import defaultdict
from datetime import timedelta
from io import StringIO
from zoneinfo import ZoneInfo

import redis
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.core.management import call_command

from apps.integrations.models import MarketplaceStoreAuthorization, SyncJob, SyncRun
from apps.permissions.services import check_user_permission
from apps.influencers.models import OutreachTask, OutreachCycleSnapshot
from apps.influencers.management.commands.capture_outreach_cycle_samples import OutreachCycleRateLimited
from apps.influencers.outreach_cycle_scheduler import KEY
from apps.influencers.scopes import filter_queryset

BJ = ZoneInfo("Asia/Shanghai")


def active(actor, now):
    tasks = OutreachTask.objects.filter(
        tenant_id=actor.tenant_id, status=OutreachTask.Status.IN_PROGRESS, is_deleted=False,
        finalized_at__isnull=True, started_at__lt=now, store__platform__platform_type="tiktok",
    ).exclude(external_product_id="").select_related("store")
    return filter_queryset(actor, tasks, "influencers.outreach.manage").order_by("-pk")


def refresh(actor, client, now):
    groups = defaultdict(list)
    for task in active(actor, now):
        if task.external_product_id:
            groups[task.store_id, task.external_product_id].append(task)
    if not client:
        return f"active_products={len(groups)}"
    for (store, product), tasks in groups.items():
        if client.exists(KEY + "cooldown"):
            return "cooldown"
        digest = hashlib.sha256(product.encode()).hexdigest()
        mark = f"{KEY}applications:{actor.tenant_id}:{store}:{digest}:{now.date()}"
        if not client.set(mark, "1", nx=True, ex=90000):
            continue
        job = job_for(actor, store)
        if not job or not job.is_enabled or job.schedule_type != "cron":
            continue
        run, created = SyncRun.objects.get_or_create(
            tenant_id=actor.tenant_id, sync_job=job,
            idempotency_key=f"applications:{now.date()}:{digest}",
            defaults=dict(run_id=f"TK-APPLY-{now:%Y%m%d}-{tasks[0].task_no}",
                          status="running", started_at=now, enqueued_at=now,
                          masked_log={"task_nos": [t.task_no for t in tasks], "business_date": str(now.date())}))
        if not created:
            continue
        try:
            updated, count = refresh_product(actor, client, now, store, product, tasks)
            run.fetched_count = count
            run.updated_count = len(updated)
            run.skipped_count = len(tasks) - len(updated)
            run.masked_log["status_filter"] = "PENDING"
            run.status = "success"
        except Exception as exc:
            run.status = "failed"
            run.failed_count = 1
            run.error_code = "APPLICATION_REFRESH_FAILED"
            run.masked_error_message = str(exc)[:160] if type(exc) is CommandError else type(exc).__name__
            raise
        finally:
            run.finished_at = timezone.now()
            run.save()
            SyncJob.objects.filter(pk=job.pk, is_enabled=True).update(
                last_run_at=run.finished_at, status="failed" if run.status == "failed" else "idle")
        return f"updated={updated}"
    return "idle"


def job_for(actor, store):
    jobs = SyncJob.objects.filter(tenant_id=actor.tenant_id, resource_type="outreach_applications",
                                  store_authorization__store_id=store, store_authorization__status="active",
                                  store_authorization__tenant_id=actor.tenant_id,
                                  store_authorization__platform="tiktok", sync_scope__owner="outreach-nightly")
    return jobs.get() if jobs.exists() else None


def register_jobs(actor, now):
    stores = set(active(actor, now).values_list("store_id", flat=True))
    auths = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=actor.tenant_id, store_id__in=stores, platform="tiktok", status="active")
    existing = set(SyncJob.objects.filter(
        tenant_id=actor.tenant_id, resource_type="outreach_applications", schedule_type="cron",
        sync_scope__owner="outreach-nightly").values_list("store_authorization_id", flat=True))
    registered = 0
    for auth in auths:
        if auth.pk in existing:
            registered += 1
            continue
        job, _ = SyncJob.objects.get_or_create(
            tenant_id=actor.tenant_id, store_authorization=auth, resource_type="outreach_applications",
            defaults=dict(integration_config_id=auth.integration_config_id, schedule_type="cron",
                          is_enabled=True, max_retry_count=0, sync_scope={
                              "owner": "outreach-nightly", "schedule": {"local_time": "21:05",
                                                                        "timezone": "Asia/Shanghai"}}))
        if job.sync_scope.get("owner") != "outreach-nightly" or job.schedule_type != "cron":
            raise CommandError("Conflicting schedule")
        registered += 1
    return registered


def refresh_product(actor, client, now, store, product, tasks):
    updated, count = [], 0
    for task in tasks:
        current = active(actor, now).filter(pk=task.pk, store_id=store, external_product_id=product,
                                           started_at=task.started_at).first()
        if not current:
            continue
        snapshots = OutreachCycleSnapshot.objects.filter(
            tenant_id=actor.tenant_id, task_id=task.pk, store_id=store, product_id=product,
            cycle_started_at=task.started_at, kind="pending_day", business_date=now.date(),
            captured_at__gte=task.started_at)
        if snapshots.exists():
            continue
        try:
            call_command("capture_outreach_cycle_samples", tenant_id=actor.tenant_id,
                         actor_id=actor.pk, task_id=task.pk, pending_daily=True,
                         commit=True, stdout=StringIO())
        except OutreachCycleRateLimited as exc:
            client.set(KEY + "cooldown", "1", ex=exc.retry_after)
            raise
        snapshot = snapshots.first()
        if not snapshot:
            raise CommandError("No verified pending snapshot after collection")
        updated.append(task.pk)
        count += len(snapshot.applications)
    return updated, count


class Command(BaseCommand):
    help = "Refresh one due active TikTok product; preview only unless --commit."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *, tenant_id, actor_id, commit, **kwargs):
        actor = get_user_model().objects.get(pk=actor_id, tenant_id=tenant_id, is_active=True)
        if not all(check_user_permission(actor, p) for p in (
                "integrations.run_live_readonly", "influencers.outreach.manage")):
            raise CommandError("Not authorized")
        if not commit:
            return refresh(actor, None, timezone.now().astimezone(BJ))
        with redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=3) as client:
            lock = client.lock(KEY + "collector", timeout=360, blocking_timeout=0)
            if not lock.acquire(blocking=False):
                return "busy"
            try:
                now = timezone.now().astimezone(BJ)
                if now.strftime("%H:%M") < "21:05":
                    return "outside nightly window"
                register_jobs(actor, now)
                SyncRun.objects.filter(
                    tenant_id=tenant_id, sync_job__resource_type="outreach_applications",
                    sync_job__sync_scope__owner="outreach-nightly", status="running",
                    started_at__lt=now - timedelta(minutes=6),
                ).update(status="failed", failed_count=1, finished_at=now,
                         error_code="APPLICATION_INTERRUPTED", masked_error_message="上次执行中断，结果未确认")
                return refresh(actor, client, now)
            finally:
                if lock.owned():
                    lock.release()
