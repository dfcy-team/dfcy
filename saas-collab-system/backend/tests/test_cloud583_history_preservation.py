from types import SimpleNamespace
import pytest
from apps.integrations.history_recovery import failure_kind, retry_block_reason
from tests.test_history_sync_batches import ctx

pytestmark = pytest.mark.django_db

def test_expired_tiktok_video_failure_is_permanent_and_actionable():
    run = SimpleNamespace(error_code="VIDEO_HISTORY_DAY_EXPIRED", masked_error_message="窗口已过期")
    assert failure_kind(run) == (
        "permanent_expiry",
        "TikTok 视频数据目标日已超出平台可查询窗口；该分段不可重试，请重新选择仍在窗口内的日期。",
    )


def test_expired_tiktok_video_segment_cannot_be_retried():
    run_qs = SimpleNamespace(exists=lambda: True)
    segment = SimpleNamespace(status="failed", runs=SimpleNamespace(filter=lambda **kwargs: run_qs))
    assert "永久超出" in retry_block_reason(SimpleNamespace(), segment)


def test_history_batch_default_remains_night_window(ctx):
    from unittest.mock import patch
    from tests.test_history_sync_batches import payload
    from apps.integrations.history_sync import create_history_batch

    user, job, _ = ctx
    data = payload([job], "cloud583-default-night")
    data.pop("execution_policy")
    with patch("apps.integrations.history_sync.validate_manual_sync_job"):
        batch = create_history_batch(user, data)
    from apps.integrations.models import HistorySyncTaskControl
    policy = HistorySyncTaskControl.objects.get(batch=batch, sync_job=job).execution_policy
    assert policy == {"mode": "night", "timezone": "Asia/Shanghai", "start_time": "20:00", "end_time": "06:00"}


def test_batch_retry_keeps_expired_video_segment_unchanged_but_retries_other_failures(ctx):
    from tests.test_history_sync_batches import create
    from apps.integrations.history_sync import batch_action
    from apps.integrations.models import SyncRun

    user, job, _ = ctx
    batch = create(user, [job], "cloud583-mixed-expiry-retry")
    expired, retryable = list(batch.segments.order_by("sequence")[:2])
    expired.status = retryable.status = "failed"
    expired.save(update_fields=["status"])
    retryable.save(update_fields=["status"])
    SyncRun.objects.create(tenant=job.tenant, sync_job=job, history_segment=expired, run_id="expired-video",
        idempotency_key="expired-video-key", status="failed", error_code="VIDEO_HISTORY_DAY_EXPIRED")
    before = expired.attempt
    from unittest.mock import patch
    with patch("apps.integrations.history_sync.validate_manual_sync_job"), patch(
        "apps.integrations.sync_services.validate_manual_sync_job",
    ):
        batch_action(batch, user, "retry_failed")
    expired.refresh_from_db()
    retryable.refresh_from_db()
    assert (expired.status, expired.attempt) == ("failed", before)
    assert (retryable.status, retryable.attempt) == ("pending", 2)


def test_tiktok_day_batch_range_adjust_is_rejected_without_deleting_segments(ctx):
    from tests.test_history_sync_batches import create
    from apps.integrations.history_sync import _range_snapshot, adjust_history_range
    from apps.integrations.models import HistorySyncSegment
    from django.utils import timezone

    user, job, _ = ctx
    job.resource_type = "affiliate_order"
    job.integration_config.platform = "tiktok"
    job.integration_config.save(update_fields=["platform"])
    job.save(update_fields=["resource_type"])
    batch = create(user, [job], "cloud583-frozen-tiktok-range")
    before = list(batch.segments.values_list("pk", flat=True))
    snapshot, _ = _range_snapshot(batch, list(batch.segments.select_related("sync_job")), timezone.now())
    assert snapshot['allowed'] is False
    assert '按已冻结的店铺自然日续跑' in snapshot['blocked_reason']
    with pytest.raises(Exception, match="按已冻结的店铺自然日续跑"):
        adjust_history_range(batch, user, {"start_date": str(batch.start_date), "end_date": str(batch.end_date), "expected_revision": snapshot["revision"]})
    assert list(HistorySyncSegment.objects.filter(batch=batch).values_list("pk", flat=True)) == before

