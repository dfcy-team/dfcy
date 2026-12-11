import json

import redis
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.permissions.services import check_user_permission

from ...models import OutreachTask
from ...outreach_cycle_scheduler import run_one_due_capture
from ...scopes import filter_queryset


def eligible_entries(actor, now):
    tasks = OutreachTask.objects.filter(
        tenant_id=actor.tenant_id, is_deleted=False, status=OutreachTask.Status.IN_PROGRESS,
        finalized_at__isnull=True, started_at__lt=now, store__platform__platform_type="tiktok",
    ).exclude(external_product_id="")
    scoped = filter_queryset(actor, tasks, "influencers.outreach.manage").order_by("pk").values_list("pk", flat=True)
    last = 0
    while True:
        # Fully consume the page before the collector opens another DB cursor.
        batch = list(scoped.filter(pk__gt=last)[:100])
        if not batch:
            return
        for task_id in batch:
            yield actor.tenant_id, task_id, actor.pk
        last = batch[-1]


class Command(BaseCommand):
    help = "Discover active TikTok outreach tasks and collect at most one pending snapshot per invocation."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--commit", action="store_true", help="Without this flag, only count scoped tasks; no platform calls.")

    def handle(self, *, tenant_id, actor_id, commit, **options):
        actor = get_user_model().objects.filter(pk=actor_id, tenant_id=tenant_id, is_active=True).first()
        if actor is None or not all(check_user_permission(actor, code) for code in (
            "integrations.run_live_readonly", "influencers.outreach.manage",
        )):
            raise CommandError("Actor is not authorized for this tenant's daily pending collection")
        now = timezone.now()
        entries = eligible_entries(actor, now)
        if not commit:
            return json.dumps({"status": "preview", "scoped_tasks": sum(1 for _ in entries)})
        try:
            with redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_connect_timeout=2, socket_timeout=2) as client:
                result = run_one_due_capture(entries, redis_client=client, now=now, pending_daily=True)
        except (redis.RedisError, ValueError, OSError) as exc:
            raise CommandError("Daily pending coordination unavailable") from exc
        return json.dumps(result)
