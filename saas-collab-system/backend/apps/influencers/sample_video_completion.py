"""Complete samples only from exact stored API identity, product and time evidence."""
import hashlib
import logging
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.db.models import Min, Q
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.tenants.models import Tenant
from .models import (
    Influencer, InfluencerRestriction, SampleFulfillment, TikTokShopVideo, TikTokVideoDailyMetric,
    TikTokVideoProduct, VideoResult, normalize_tiktok_username,
)

logger = logging.getLogger(__name__)
REPORT_MATCH_STATUSES = ("shipped", "delivered", "overdue")


def confirmed_report_metrics():
    return TikTokVideoDailyMetric.objects.filter(
        batch__status="completed", quality_status__in=["passed", "degraded"],
    )


def earliest_report_day(video):
    return confirmed_report_metrics().filter(
        tenant_id=video.tenant_id, store_id=video.store_id, video_id=video.pk,
        batch__tenant_id=video.tenant_id, batch__store_id=video.store_id,
    ).aggregate(day=Min("metric_date"))["day"]


def enqueue_video_completion(*, tenant_id, store_id, video_ids):
    ids = sorted(set(video_ids))
    if not ids:
        return

    def dispatch():
        from .tasks import reconcile_sample_videos_task
        try:
            reconcile_sample_videos_task.delay(tenant_id=tenant_id, store_id=store_id, video_ids=ids)
        except Exception:
            # Ingestion has committed; the nightly sweep repairs a missed dispatch.
            logger.exception("Video completion dispatch failed tenant=%s store=%s", tenant_id, store_id)
    transaction.on_commit(dispatch)


def enqueue_registered_video_completion(result):
    if not result.store_id or result.platform.casefold() != "tiktok":
        return
    ids = TikTokShopVideo.objects.filter(
        tenant_id=result.tenant_id, store_id=result.store_id, external_video_id=result.external_content_id,
    ).values_list("pk", flat=True)
    enqueue_video_completion(tenant_id=result.tenant_id, store_id=result.store_id, video_ids=ids)


@transaction.atomic
def complete_sample_from_video(*, actor, video_id, apply=True, details=None, expected_report_match=None):
    from .services import transition_sample_fulfillment

    tenants = Tenant.objects.select_for_update() if apply else Tenant.objects
    tenants.get(pk=actor.tenant_id)
    actor.refresh_from_db()
    if not actor.is_active or actor.user_type != CustomUser.UserType.INTERNAL:
        return "invalid_actor"
    videos = TikTokShopVideo.objects.select_for_update() if apply else TikTokShopVideo.objects
    video = videos.select_related("store").get(
        tenant_id=actor.tenant_id, pk=video_id,
    )
    if details is not None:
        details.update(video_id=video.pk, external_video_id=video.external_video_id,
                       store=video.store.code, handle=video.creator_username)
    results = VideoResult.objects.select_for_update() if apply else VideoResult.objects
    registered = list(results.filter(
        tenant_id=actor.tenant_id, platform__iexact="tiktok", external_content_id=video.external_video_id,
    ).order_by("pk")[:2])
    if len(registered) > 1:
        return "registered_identity_conflict"
    published = video.published_at
    if published is None and registered:
        # A registered exact video may have a verified timestamp even when the
        # API omits it. Identity/store are checked below before any mutation.
        published = registered[0].published_at
    if video.video_type == "self_operated":
        return "self_operated"
    now = timezone.now()
    report_day = None
    if published is None:
        try:
            report_timezone = ZoneInfo(video.store.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return "report_timezone_unknown"
        report_day = earliest_report_day(video)
        if report_day is None or report_day > timezone.localdate(now, report_timezone):
            return "publication_unknown"
    elif not timezone.is_aware(published) or published > now:
        return "publication_unknown"
    if details is not None:
        details.update(published_at=published.isoformat() if published else "",
                       publication_source="report_date" if report_day else "api" if video.published_at else "registered_video",
                       first_report_date=report_day.isoformat() if report_day else None)
    handle = normalize_tiktok_username(video.creator_username)
    if not handle:
        return "identity_unknown"
    digest = hashlib.sha256(handle.encode("utf-8")).hexdigest()
    creators = list(Influencer.objects.filter(
        tenant_id=actor.tenant_id, platform__iexact="tiktok", canonical_handle_digest=digest,
    ).order_by("pk")[:2])
    if len(creators) != 1 or (video.influencer_id and video.influencer_id != creators[0].pk):
        return "identity_ambiguous"
    creator = creators[0]
    if InfluencerRestriction.objects.filter(
        tenant_id=actor.tenant_id, influencer=creator, is_blacklisted=True,
    ).exists():
        return "blacklisted"
    products = set(TikTokVideoProduct.objects.filter(
        tenant_id=actor.tenant_id, video=video, source="api", parse_status="parsed",
    ).exclude(external_product_id="").values_list("external_product_id", flat=True))
    if not products:
        return "product_unknown"
    samples = SampleFulfillment.objects.select_for_update() if apply else SampleFulfillment.objects
    samples = samples.filter(
        tenant_id=actor.tenant_id, influencer=creator, store_id=video.store_id, is_deleted=False,
        status__in=["shipped", "delivered", "overdue", "published", "completed"],
    ).filter(Q(external_product_id__in=products) | Q(items__external_product_id__in=products)).distinct().order_by("pk")
    eligible = []
    for sample in samples:
        times = [value for value in (sample.shipped_at, sample.sample_sent_at) if value]
        if not times or any(not timezone.is_aware(value) for value in times):
            continue
        if report_day:
            if report_day < timezone.localdate(max(times), report_timezone):
                continue
        elif published <= max(times):
            continue
        item_products = set(sample.items.filter(tenant_id=actor.tenant_id).exclude(
            external_product_id="",
        ).values_list("external_product_id", flat=True))
        required = item_products | ({sample.external_product_id} if sample.external_product_id else set())
        if required and required.issubset(products):
            eligible.append(sample)
    # Prefer an in-window match. Never break ties or guess a missing shipment date.
    if len(eligible) > 1 and all(s.shipped_at for s in eligible):
        in_window = []
        for candidate in eligible:
            end = candidate.shipped_at + timedelta(days=20)
            if candidate.video_deadline_at:
                end = min(end, candidate.video_deadline_at)
            if report_day:
                within = report_day <= timezone.localdate(end, report_timezone)
            else:
                within = published <= end
            if within:
                in_window.append(candidate)
        # Keep the original ambiguity guard when all candidates are late.
        eligible = in_window or eligible
    if details is not None:
        details["candidate_samples"] = [s.fulfillment_no for s in eligible]
    if len(eligible) != 1:
        return "multiple_samples" if eligible else "no_eligible_sample"
    sample = eligible[0]
    if expected_report_match is not None and expected_report_match != (sample.pk, report_day):
        return "report_match_changed"
    if report_day and report_day == timezone.localdate(max(
        value for value in (sample.shipped_at, sample.sample_sent_at) if value
    ), report_timezone):
        return "report_same_day_as_sample"
    if details is not None:
        details.update(sample_id=sample.pk, sample_no=sample.fulfillment_no, order_no=sample.sample_order_no,
                       previous_status=sample.status, sample_version=sample.version)
    if not sample.sample_order_no.strip():
        return "sample_order_unknown"
    if SampleFulfillment.objects.filter(
        tenant_id=actor.tenant_id, store_id=sample.store_id,
        sample_order_no=sample.sample_order_no, is_deleted=False,
    ).exclude(pk=sample.pk).exists():
        return "sample_order_conflict"
    if registered:
        result = registered[0]
        if (result.influencer_id != creator.pk or result.store_id != video.store_id
                or result.content_type != "video" or result.published_at != published
                or result.sample_fulfillment_id not in (None, sample.pk)
                or result.outreach_task_id not in (None, sample.outreach_task_id)):
            return "registered_identity_conflict"
    if sample.status == "completed":
        return "already_completed"
    if report_day and sample.status not in REPORT_MATCH_STATUSES:
        return "report_status_not_eligible"
    if not apply:
        return "would_complete"
    if registered:
        result.sample_fulfillment = sample
        result.outreach_task_id = sample.outreach_task_id
        result.save(update_fields=["sample_fulfillment", "outreach_task", "updated_at"])
    else:
        VideoResult.objects.create(
            tenant_id=actor.tenant_id, influencer=creator, store=video.store,
            sample_fulfillment=sample, outreach_task_id=sample.outreach_task_id,
            platform="tiktok", content_type="video", external_content_id=video.external_video_id,
            title=video.title[:240], published_at=published, metric_date=report_day or published.date(),
            currency=video.store.currency, source="api_sample_report_match" if report_day else "api_sample_completion",
        )
    from .completion_provenance import completion_reason, report_completion_reason
    provenance = dict(tenant_id=actor.tenant_id, sample_id=sample.pk, actor_id=actor.pk, raw_id=video.pk)
    reason = (report_completion_reason(**provenance, report_date=report_day)
              if report_day else completion_reason(**provenance, external_id=video.external_video_id))
    transition_sample_fulfillment(
        user=actor, fulfillment=sample, status="completed", expected_version=sample.version,
        confirm_terminal=True, reason=reason,
    )
    return "completed"
