import logging
from datetime import datetime

from celery import shared_task
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.tenants.models import Tenant

from .attribution import parse_performance_date, refresh_order_attributions
from .bd_config import bd_performance_settings
from .models import AffiliateImportState, AffiliateOrderSnapshot, SampleFulfillment
from .services import SAMPLE_TIMEOUT_CANDIDATE_STATUSES, mark_overdue_sample_fulfillments


logger = logging.getLogger(__name__)


@shared_task(name="influencers.reconcile_sample_videos")
def reconcile_sample_videos_task(tenant_id, store_id, video_ids=None):
    from collections import Counter
    from .models import TikTokShopVideo, VideoResult
    from .sample_video_completion import complete_sample_from_video

    actor = CustomUser.objects.filter(
        tenant_id=tenant_id, is_active=True, user_type=CustomUser.UserType.INTERNAL,
    ).order_by("pk").first()
    if actor is None:
        return {"skipped_without_actor": 1}
    videos = TikTokShopVideo.objects.filter(tenant_id=tenant_id, store_id=store_id)
    if video_ids is not None:
        videos = videos.filter(pk__in=video_ids)
    counts = Counter()
    registered = VideoResult.objects.filter(
        tenant_id=tenant_id, store_id=OuterRef("store_id"), platform__iexact="tiktok",
        external_content_id=OuterRef("external_video_id"), published_at__isnull=False,
    )
    known = videos.annotate(_registered_publication=Exists(registered)).filter(
        Q(published_at__isnull=False) | Q(_registered_publication=True),
    )
    counts["publication_unknown"] = videos.count() - known.count()
    videos = known
    for pk in videos.order_by("pk").values_list("pk", flat=True).iterator(chunk_size=200):
        try:
            counts[complete_sample_from_video(actor=actor, video_id=pk)] += 1
        except Exception:
            counts["failed"] += 1
            logger.exception("Sample video reconciliation failed tenant=%s video=%s", tenant_id, pk)
    return dict(counts)


@shared_task(name="influencers.dispatch_nightly_sample_video_reconciliation")
def dispatch_nightly_sample_video_reconciliation_task():
    from .models import TikTokShopVideo

    stores = TikTokShopVideo.objects.order_by().values_list(
        "tenant_id", "store_id",
    ).distinct()
    queued = 0
    for tenant_id, store_id in stores.iterator(chunk_size=200):
        reconcile_sample_videos_task.delay(tenant_id=tenant_id, store_id=store_id)
        queued += 1
    return {"queued_stores": queued}


@shared_task(name="influencers.capture_due_outreach_cycles", ignore_result=True, time_limit=300)
def capture_due_outreach_cycles_task():
    import redis
    from django.conf import settings

    from .outreach_cycle_scheduler import pilot_entries, run_one_due_capture

    if not settings.OUTREACH_CYCLE_PILOT_ENABLED:
        return {"status": "disabled"}
    try:
        entries = pilot_entries(settings.OUTREACH_CYCLE_PILOT_TASKS)
    except ValueError:
        logger.warning("Outreach cycle pilot configuration rejected")
        return {"status": "invalid_configuration"}
    if not entries:
        return {"status": "no_enrollment"}
    try:
        with redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_connect_timeout=2, socket_timeout=2) as client:
            return run_one_due_capture(
                entries, redis_client=client, now=timezone.now(),
                pending_daily=settings.OUTREACH_CYCLE_PILOT_PENDING_DAILY,
                use_completed_window=not settings.OUTREACH_CYCLE_PILOT_PENDING_DAILY,
            )
    except (redis.RedisError, ValueError, OSError):
        logger.warning("Outreach cycle pilot coordinator unavailable")
        return {"status": "coordination_unavailable"}


HISTORICAL_ATTRIBUTION_SOURCE = "bd_settlement_v2_history"
HISTORICAL_ATTRIBUTION_BATCH_SIZE = 5000


@shared_task(name="influencers.advance_monthly_affiliate_refresh")
def advance_monthly_affiliate_refresh_task():
    from django.conf import settings

    from .monthly_affiliate import enrollments, run_monthly_refresh

    results = {}
    for tenant_id, actor_id in enrollments(settings.MONTHLY_AFFILIATE_REFRESH_ACTORS):
        results[tenant_id] = run_monthly_refresh(tenant_id, actor_id)
    return results


@shared_task(name="influencers.refresh_affiliate_order_attributions")
def refresh_affiliate_order_attributions_task(
    tenant_id, changed_since=None, order_ids=None, start_date=None, end_date=None, incremental=False,
):
    """Refresh both deterministic attribution modes for one tenant only."""
    from .attribution import STRICT_PRODUCT_MATCH_POLICY

    result = {"tenant_id": tenant_id, "modes": {}}
    if not Tenant.objects.filter(pk=tenant_id).exists():
        return {**result, "status": "tenant_not_found"}

    scoped = order_ids is not None or start_date is not None or end_date is not None
    if incremental or (not scoped and changed_since is None):
        return _refresh_pending_orders(tenant_id)
    parsed_changed_since = None
    parsed_start = parse_performance_date(start_date, field="start_date") if start_date is not None else None
    parsed_end = parse_performance_date(end_date, field="end_date") if end_date is not None else None
    if changed_since:
        parsed_changed_since = datetime.fromisoformat(changed_since)
        if timezone.is_naive(parsed_changed_since):
            parsed_changed_since = timezone.make_aware(parsed_changed_since, timezone.get_current_timezone())
    with transaction.atomic():
        # The tenant lock serializes duplicate deliveries and advances the history
        # cursor only after both attribution modes complete successfully.
        tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
        state, _ = AffiliateImportState.objects.select_for_update().get_or_create(
            tenant=tenant,
            source=HISTORICAL_ATTRIBUTION_SOURCE,
        )
        try:
            cursor_id = max(0, int(state.cursor or "0"))
        except (TypeError, ValueError):
            cursor_id = 0
        historical_ids = list(
            AffiliateOrderSnapshot.objects.filter(
                tenant=tenant,
                pk__gt=cursor_id,
                updated_at__lt=parsed_changed_since,
            ).order_by("pk").values_list("pk", flat=True)[:HISTORICAL_ATTRIBUTION_BATCH_SIZE]
        ) if parsed_changed_since is not None and not scoped else []
        for mode in ("strict", "fallback"):
            result["modes"][mode] = refresh_order_attributions(
                tenant=tenant,
                attribution=mode,
                changed_since=parsed_changed_since,
                order_ids=order_ids if scoped else historical_ids,
                start_date=parsed_start,
                end_date=parsed_end,
                deletion_limit=10000 - sum(item["deleted"] for item in result["modes"].values()),
            )
        cycle_completed = not scoped and parsed_changed_since is not None and not historical_ids
        state.cursor = (
            state.cursor if scoped else
            "0" if cycle_completed else str(historical_ids[-1] if historical_ids else cursor_id)
        )
        state.last_row_count = len(historical_ids)
        state.last_error_code = ""
        state.status = AffiliateImportState.Status.IDLE
        state.save(update_fields=["cursor", "last_row_count", "last_error_code", "status", "updated_at"])
        result["historical_backfill"] = {
            "batch_size": len(historical_ids),
            "cursor": state.cursor,
            "cycle_completed": cycle_completed,
        }
    result["status"] = "completed"
    result["strict_product_match"] = STRICT_PRODUCT_MATCH_POLICY
    return result


@shared_task(name="influencers.dispatch_daily_affiliate_order_attribution_refreshes", queue="celery")
def dispatch_daily_affiliate_order_attribution_refreshes_task():
    """Queue one tenant-isolated attribution refresh for tenants with order facts."""
    tenant_ids = list(
        AffiliateOrderSnapshot.objects.order_by()
        .values_list("tenant_id", flat=True)
        .distinct()
    )
    queued_tenant_ids = []
    skipped_tenant_ids = []
    for tenant_id in tenant_ids:
        if not bd_performance_settings(tenant_id)["daily_attribution_reconciliation_enabled"]:
            skipped_tenant_ids.append(tenant_id)
            continue
        refresh_affiliate_order_attributions_task.delay(
            tenant_id=tenant_id,
            incremental=True,
        )
        queued_tenant_ids.append(tenant_id)
    return {
        "status": "queued",
        "tenant_count": len(queued_tenant_ids),
        "tenant_ids": queued_tenant_ids,
        "skipped_tenant_ids": skipped_tenant_ids,
        "incremental": True,
    }


DELTA_SOURCE = "bd_order_delta_v1"


@shared_task(name="influencers.dispatch_archive_gmv", queue="celery", ignore_result=True)
def dispatch_archive_gmv():
    from .archive_gmv import SOURCE

    enrolled = AffiliateImportState.objects.filter(
        source=SOURCE, last_data_time__isnull=False,
    ).values_list("tenant_id", flat=True)
    for tenant_id in enrolled:
        refresh_archive_gmv_task.apply_async(args=(tenant_id,), expires=840)


@shared_task(name="influencers.refresh_archive_gmv", queue="celery", time_limit=780)
def refresh_archive_gmv_task(tenant_id):
    from .archive_gmv import SOURCE, refresh_archive_gmv

    state = AffiliateImportState.objects.filter(
        tenant_id=tenant_id, source=SOURCE, last_data_time__isnull=False,
    ).select_related("tenant").first()
    if not state:
        return {"status": "not_enrolled"}
    return refresh_archive_gmv(state.tenant, dry_run=False)


def mark_affiliate_changes(tenant, ids):
    """Called inside the tenant-locked import transaction, including partial CSV imports."""
    if not ids:
        return
    earliest = AffiliateOrderSnapshot.objects.filter(
        tenant=tenant, pk__in=ids,
    ).order_by("updated_at", "pk").values_list("updated_at", "pk").first()
    state, _ = AffiliateImportState.objects.get_or_create(tenant=tenant, source=DELTA_SOURCE)
    if state.last_data_time is None or earliest < (state.last_data_time, int(state.cursor)):
        state.last_data_time, first_id = earliest
        state.cursor = str(first_id)
        state.save(update_fields=["last_data_time", "cursor", "updated_at"])


def _refresh_pending_orders(tenant_id):
    # All writers and both delivery paths serialize on Tenant. Keep each batch
    # and its (timestamp, pk) resume position in the same transaction.
    count = 0
    while True:
        with transaction.atomic():
            tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
            state = AffiliateImportState.objects.select_for_update().filter(
                tenant=tenant, source=DELTA_SOURCE, last_data_time__isnull=False,
            ).first()
            if not state:
                return {"tenant_id": tenant_id, "status": "completed", "orders": count}
            rows = list(AffiliateOrderSnapshot.objects.filter(
                Q(updated_at__gt=state.last_data_time) |
                Q(updated_at=state.last_data_time, pk__gte=int(state.cursor)),
                tenant=tenant,
            ).order_by("updated_at", "pk").values_list("updated_at", "pk")[:5001])
            batch = rows[:5000]
            if batch:
                refresh_affiliate_order_attributions_task.run(
                    tenant_id=tenant_id, order_ids=[pk for _, pk in batch],
                )
            count += len(batch)
            state.last_row_count = len(batch)
            state.last_data_time = rows[5000][0] if len(rows) > 5000 else None
            state.cursor = str(rows[5000][1]) if len(rows) > 5000 else ""
            state.save(update_fields=["last_data_time", "cursor", "last_row_count", "updated_at"])
            if not state.cursor:
                return {"tenant_id": tenant_id, "status": "completed", "orders": count}


@shared_task(name="influencers.mark_overdue_sample_fulfillments")
def mark_overdue_sample_fulfillments_task():
    """Daily tenant-isolated reconciliation; it never calls an external platform."""
    now = timezone.now()
    tenant_ids = list(
        SampleFulfillment.objects.filter(
            is_deleted=False,
            video_deadline_at__lt=now,
            status__in=SAMPLE_TIMEOUT_CANDIDATE_STATUSES,
        )
        .filter(Q(outreach_task__isnull=True) | Q(outreach_task__is_deleted=False))
        .values_list("tenant_id", flat=True)
        .distinct()
    )
    result = {
        "tenants": 0,
        "marked": 0,
        "skipped_with_video": 0,
        "skipped_without_actor": 0,
        "notifications_created": 0,
    }
    for tenant_id in tenant_ids:
        actor = (
            CustomUser.objects.filter(
                tenant_id=tenant_id,
                is_active=True,
                user_type=CustomUser.UserType.INTERNAL,
            )
            .filter(
                Q(owned_sample_fulfillments__is_deleted=False)
                | Q(owned_outreach_tasks__is_deleted=False)
            )
            .distinct()
            .order_by("id")
            .first()
        )
        if actor is None:
            result["skipped_without_actor"] += 1
            logger.warning("No active internal audit actor for overdue samples tenant=%s", tenant_id)
            continue
        tenant_result = mark_overdue_sample_fulfillments(
            actor=actor,
            tenant=actor.tenant,
            now=now,
            notify_overdue=bd_performance_settings(tenant_id)["sample_overdue_notification_enabled"],
        )
        result["tenants"] += 1
        result["marked"] += tenant_result["marked"]
        result["skipped_with_video"] += tenant_result["skipped_with_video"]
        result["notifications_created"] += tenant_result.get("notifications_created", 0)
    return result
