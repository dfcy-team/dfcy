from datetime import UTC, date, datetime
from unittest.mock import Mock, call

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.influencers import monthly_affiliate as monthly
from apps.influencers.models import AffiliateImportState
from apps.integrations.history_sync import batch_data, create_history_batch, dispatch_history_segments, history_validation_job
from apps.integrations.models import HistorySyncBatch, SyncCursor
from tests.test_affiliate_daily_ingestion import context, fetch, trial, write  # noqa: F401
from tests.test_sync_runtime_budget import empty_delivery_broker  # noqa: F401


NOW = datetime(2026, 10, 1, 14, 15, tzinfo=UTC)


@pytest.mark.parametrize("now,start,end", [
    (datetime(2026, 12, 1, tzinfo=UTC), date(2026, 10, 1), date(2026, 10, 31)),
    (datetime(2026, 12, 31, 16, tzinfo=UTC), date(2026, 11, 1), date(2026, 11, 30)),
    (datetime(2028, 4, 1, tzinfo=UTC), date(2028, 2, 1), date(2028, 2, 29)),
])
def test_settlement_month_skips_one_calendar_month(now, start, end):
    assert monthly.settlement_month(now) == (start, end)


def test_configuration_is_explicit_and_rejects_duplicate_tenants():
    assert monthly.enrollments("") == []
    assert monthly.enrollments("1:2, 3:4") == [(1, 2), (3, 4)]
    with pytest.raises(ValueError):
        monthly.enrollments("1:2, 1:3")


@pytest.mark.django_db
def test_month_close_orders_then_attribution_then_report(trial, monkeypatch, empty_delivery_broker):
    job = trial.job
    actor = job.integration_config.created_by
    actor.is_superuser = True
    actor.save(update_fields=["is_superuser"])
    job.status, job.lock_token, job.lock_expires_at = "idle", "", None
    job.sync_scope = {"affiliate": trial.policy, "schedule": {"local_time": "03:00"}}
    job.save()
    monkeypatch.setattr(timezone, "now", lambda: NOW)
    validate = Mock()
    monkeypatch.setattr("apps.integrations.history_sync.validate_manual_sync_job", validate)
    attribution = Mock(return_value={"deleted": 3})
    report = Mock(return_value={
        "eligibility_diagnostic": {"eligibility_complete": True, "order_row_count": 1},
        "rate_missing": False,
        "zero_gmv_diagnostic": {
            "missing_estimated_commission_base_count": 0, "missing_actual_standard_commission_count": 1,
            "missing_actual_ads_commission_count": 0, "missing_sample_cost_count": 0,
        },
    })
    monkeypatch.setattr(monthly, "refresh_order_attributions", attribution)
    monkeypatch.setattr(monthly, "build_bd_performance", report)

    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk, now=NOW.replace(hour=13, minute=59)) == "waiting_creation_window"
    assert not HistorySyncBatch.objects.exists()
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "orders_queued"
    batch = HistorySyncBatch.objects.get()
    assert batch.segments.count() == 31
    assert batch.task_controls.get().execution_policy["start_time"] == "22:00"
    assert batch.task_controls.get().execution_policy["end_time"] == "00:00"
    assert validate.call_count == 2
    first, last = batch.segments.order_by("sequence").first(), batch.segments.order_by("sequence").last()
    assert history_validation_job(job, first).sync_scope["affiliate"]["trial_days"] == ["2026-08-01"]
    assert history_validation_job(job, last).sync_scope["affiliate"]["trial_days"] == ["2026-08-31"]
    job.refresh_from_db()
    assert job.sync_scope["schedule"] == {"local_time": "03:00"}
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "orders_pending"
    assert HistorySyncBatch.objects.count() == 1
    with pytest.raises(ValidationError, match="reserved"):
        create_history_batch(actor, {"job_ids": [job.pk], "idempotency_key": batch.idempotency_key})

    batch.segments.filter(pk=first.pk).update(status="failed")
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "orders_failed"
    enqueue = Mock()
    assert dispatch_history_segments(enqueue, now=NOW) == 0
    enqueue.assert_not_called()
    batch.status = "completed"
    batch.save(update_fields=["status"])
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "order_coverage_incomplete"
    attribution.assert_not_called()
    report.assert_not_called()
    batch.segments.update(status="success")
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "attributed"
    assert monthly.month_close_stage(batch) == "performance_pending"
    window = {"tenant": job.tenant, "start_date": batch.start_date, "end_date": batch.end_date}
    assert attribution.call_args_list == [
        call(**window, attribution="strict", deletion_limit=10000),
        call(**window, attribution="fallback", deletion_limit=9997),
    ]
    report.assert_not_called()
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "performance_incomplete"
    assert monthly.run_monthly_refresh(job.tenant_id, actor.pk) == "performance_incomplete"
    assert report.call_count == 2
    state = AffiliateImportState.objects.get(tenant=job.tenant, source="bd_month_close:2026-08")
    assert state.last_error_code == "PERFORMANCE_SOURCE_INCOMPLETE"
    visible = batch_data(batch, [job.pk], [job.pk])
    assert visible["month_close_stage"] == "performance_incomplete"
    assert visible["range_adjustment"]["allowed"] is False
    assert "month_close_stage" not in batch_data(batch, [])


@pytest.mark.django_db
def test_monthly_adapter_preserves_daily_cursors_and_defers_bd(trial):
    trial.adapter.scope["affiliate_plan"]["monthly_history"] = True
    assert write(trial, fetch(trial))[0]["action"] == "created"
    trial.run.refresh_from_db()
    assert not trial.run.masked_log.get("affiliate_refresh_pending")
    assert not SyncCursor.objects.filter(sync_job=trial.job).exists()
