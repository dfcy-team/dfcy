from datetime import UTC, date, datetime
import json
from unittest.mock import Mock
import pytest
from rest_framework.exceptions import ValidationError
from django.test import override_settings
from apps.influencers import monthly_affiliate as monthly
from apps.influencers.models import AffiliateImportState
from apps.integrations.history_sync import AFFILIATE_MONTH_KEY, batch_data, create_history_batch
from apps.integrations.models import HistorySyncBatch, HistorySyncTaskControl, SyncJob
from apps.permissions.models import Permission
from tests.test_tiktok_history_sync import tkctx, _valid_affiliate_adapter
from tests.test_affiliate_daily_ingestion import context, trial, fetch, write

NOW = datetime(2026, 12, 1, 14, 15, tzinfo=UTC)


@pytest.fixture
def monthly_context(tkctx, settings, monkeypatch):
    actor, job, role = tkctx
    job.resource_type = 'affiliate_order'
    job.sync_scope = {**job.sync_scope, 'affiliate': {'snapshot_source': 'orders', 'site': 'PH',
        'historical_start': '2026-11-01', 'history_only_window': {'start_date': '2026-10-01', 'end_date': '2026-10-31'}}}
    job.save(update_fields=['resource_type', 'sync_scope'])
    for code in monthly.PERMISSIONS[2:]:
        permission, _ = Permission.objects.get_or_create(code=code,
            defaults={'name': code, 'module': 'influencers', 'action': 'view'})
        role.permissions.add(permission)
    settings.MONTHLY_AFFILIATE_REFRESH_ENABLED = True
    settings.MONTHLY_AFFILIATE_REFRESH_ACTORS = f'{actor.tenant_id}:{actor.pk}'
    monkeypatch.setattr('django.utils.timezone.now', lambda: NOW)
    monkeypatch.setattr('apps.integrations.history_sync.validate_manual_sync_job', _valid_affiliate_adapter)
    monkeypatch.setattr('apps.integrations.management.commands.plan_tiktok_affiliate_month.validate_manual_sync_job', _valid_affiliate_adapter)
    return actor, job, role


@pytest.mark.parametrize('now,start,end', [
    (datetime(2026, 12, 1, tzinfo=UTC), date(2026, 10, 1), date(2026, 10, 31)),
    (datetime(2027, 1, 1, tzinfo=UTC), date(2026, 11, 1), date(2026, 11, 30)),
    (datetime(2028, 4, 1, tzinfo=UTC), date(2028, 2, 1), date(2028, 2, 29)),
])
def test_calendar_settlement_lag(now, start, end):
    assert monthly.settlement_month(now) == (start, end)


@override_settings(MONTHLY_AFFILIATE_REFRESH_ENABLED=False)
def test_disabled_scheduler_has_no_identity_or_database_work(monkeypatch):
    from apps.influencers.tasks import advance_monthly_affiliate_refresh_task
    lookup = Mock(side_effect=AssertionError('must not read users'))
    monkeypatch.setattr(monthly, 'get_user_model', lookup)
    assert monthly.run_monthly_refresh(1, 2) == 'disabled'
    assert advance_monthly_affiliate_refresh_task() == {'status': 'disabled'}
    lookup.assert_not_called()


def test_explicit_enrollment_validation():
    assert monthly.enrollments('') == []
    assert monthly.enrollments('1:2,3:4') == [(1, 2), (3, 4)]
    for value in ('1:2,1:3', '0:2', '1:x'):
        with pytest.raises(ValueError): monthly.enrollments(value)


@pytest.mark.django_db
@pytest.mark.parametrize('source_complete', [True, False])
def test_frozen_grouped_month_and_ordered_bd_stages(monthly_context, monkeypatch, source_complete):
    actor, job, _ = monthly_context
    before = json.loads(json.dumps(job.sync_scope))
    attribution = Mock(return_value={'deleted': 3})
    report = Mock(return_value={'eligibility_diagnostic': {'eligibility_complete': True, 'order_row_count': 1},
        'rate_missing': False, 'zero_gmv_diagnostic': {key: 0 for key in (
            'missing_estimated_commission_base_count', 'missing_actual_standard_commission_count',
            'missing_actual_ads_commission_count', 'missing_sample_cost_count')}})
    if not source_complete:
        report.return_value['zero_gmv_diagnostic']['missing_actual_standard_commission_count'] = 1
    monkeypatch.setattr(monthly, 'refresh_order_attributions', attribution)
    monkeypatch.setattr(monthly, 'build_bd_performance', report)
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW.replace(hour=13, minute=59)) == 'waiting_creation_window'
    assert not HistorySyncBatch.objects.exists()
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'orders_queued'
    batch = HistorySyncBatch.objects.get()
    segments = list(batch.segments.order_by('sequence'))
    assert len(segments) == 5
    assert [day for s in segments for day in s.scope['local_dates']] == [f'2026-10-{n:02d}' for n in range(1, 32)]
    assert all(1 <= len(s.scope['local_dates']) <= 7 and s.scope.get('_frozen_adapter_plan') for s in segments)
    assert batch.task_controls.get().execution_policy['start_time'] == '22:00'
    assert batch.task_controls.get().execution_policy['end_time'] == '00:00'
    assert SyncJob.objects.get(pk=job.pk).sync_scope == before
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'orders_pending'
    assert HistorySyncBatch.objects.count() == 1
    with pytest.raises(ValidationError, match='reserved'):
        create_history_batch(actor, {'job_ids': [job.pk], 'idempotency_key': AFFILIATE_MONTH_KEY+'2026-10'})
    for prefix in (AFFILIATE_MONTH_KEY.upper(), AFFILIATE_MONTH_KEY.replace('tk-', 'tḱ-')):
        with pytest.raises(ValidationError, match='reserved'):
            create_history_batch(actor, {'job_ids': [job.pk], 'idempotency_key': prefix+'2026-10'})
    batch.status = 'completed'
    batch.save(update_fields=['status'])
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'order_coverage_incomplete'
    attribution.assert_not_called()
    batch.segments.update(status='success')
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'attributed'
    assert attribution.call_count == 2
    assert attribution.call_args_list[0].kwargs['deletion_limit'] == 10000
    assert attribution.call_args_list[1].kwargs['deletion_limit'] == 9997
    report.assert_not_called()
    assert monthly.month_close_stage(batch) == 'performance_pending'
    terminal = 'complete' if source_complete else 'performance_incomplete'
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == terminal
    assert report.call_count == 2
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == terminal
    assert report.call_count == 2
    assert AffiliateImportState.objects.get(source=monthly._state_source(batch)).cursor == 'complete'
    shown = batch_data(batch, [job.pk], [job.pk])
    assert shown['month_close_stage'] == terminal
    assert not shown['range_adjustment']['allowed']
    assert 'month_close_stage' not in batch_data(batch, [])


@pytest.mark.django_db
def test_missing_job_cohort_or_revoked_permission_blocks_bd(monthly_context, monkeypatch):
    actor, job, role = monthly_context
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'orders_queued'
    batch = HistorySyncBatch.objects.get()
    batch.segments.update(status='success')
    batch.status = 'completed'
    batch.save(update_fields=['status'])
    other = SyncJob.objects.create(tenant=job.tenant, integration_config=job.integration_config,
        store_authorization=job.store_authorization, resource_type='video_metrics')
    HistorySyncTaskControl.objects.create(batch=batch, sync_job=other, authorized_by=actor,
        authority_assigned=True, execution_policy=monthly.MONTH_CLOSE_POLICY)
    assert not monthly._full_coverage(batch)
    advance = Mock()
    monkeypatch.setattr(monthly, '_advance_bd', advance)
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'order_coverage_incomplete'
    role.permissions.remove(Permission.objects.get(code='influencers.outreach.view'))
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'actor_not_authorized'
    advance.assert_not_called()


@pytest.mark.django_db
def test_no_implicit_window_approval_or_disabled_job_enrollment(monthly_context):
    actor, job, _ = monthly_context
    job.sync_scope['affiliate'].pop('history_only_window')
    job.save(update_fields=['sync_scope'])
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'batch_not_created'
    assert not HistorySyncBatch.objects.exists()
    assert 'history_only_window' not in SyncJob.objects.get(pk=job.pk).sync_scope['affiliate']
    job.is_enabled = False
    job.save(update_fields=['is_enabled'])
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'no_enabled_jobs'


@pytest.mark.django_db
def test_monthly_adapter_suppresses_per_segment_bd_refresh_and_keeps_daily_cursor(trial):
    from apps.integrations.models import SyncCursor
    trial.adapter.scope['affiliate_plan']['monthly_history'] = True
    assert write(trial, fetch(trial))[0]['action'] == 'created'
    trial.run.refresh_from_db()
    assert not trial.run.masked_log.get('affiliate_refresh_pending')
    assert not SyncCursor.objects.filter(sync_job=trial.job).exists()


@pytest.mark.django_db
def test_previous_month_finishes_bd_after_calendar_rollover(monthly_context, monkeypatch):
    actor, _, _ = monthly_context
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'orders_queued'
    batch = HistorySyncBatch.objects.get()
    batch.segments.update(status='success')
    batch.status = 'completed'
    batch.save(update_fields=['status'])
    attribution = Mock(return_value={'deleted': 0})
    report = Mock(return_value={'eligibility_diagnostic': {'eligibility_complete': True, 'order_row_count': 1},
        'rate_missing': False, 'zero_gmv_diagnostic': {key: 0 for key in (
            'missing_estimated_commission_base_count', 'missing_actual_standard_commission_count',
            'missing_actual_ads_commission_count', 'missing_sample_cost_count')}})
    monkeypatch.setattr(monthly, 'refresh_order_attributions', attribution)
    monkeypatch.setattr(monthly, 'build_bd_performance', report)
    january = datetime(2026, 12, 31, 16, 5, tzinfo=UTC)
    # This is Jan 1 BJT, outside creation hours and with a newer target month.
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=january) == 'attributed'
    assert attribution.call_args.kwargs['start_date'] == date(2026, 10, 1)
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=january) == 'complete'
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=january) == 'waiting_creation_window'
    assert HistorySyncBatch.objects.count() == 1


@pytest.mark.django_db
def test_legacy_invalid_timezone_returns_source_failure_without_unhandled_zone_error(monthly_context):
    from apps.masterdata.models import StoreMaster
    actor, job, _ = monthly_context
    StoreMaster.objects.filter(pk=job.store_authorization.store_id).update(timezone='Invalid/Legacy-Zone')
    assert monthly.run_monthly_refresh(actor.tenant_id, actor.pk, now=NOW) == 'batch_not_created'
    assert not HistorySyncBatch.objects.exists()
