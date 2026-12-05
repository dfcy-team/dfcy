from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.integrations.models import SyncJob, SyncCursor, CollectionUnitReceipt, MarketplaceStoreAuthorization
from apps.integrations import ads_sync, gmv_max_job, scheduler, sync_services
from apps.integrations.adapters import get_adapter_for_config
from apps.integrations.gmv_max_job import TikTokGmvMaxAdapter
from apps.integrations.platform_capabilities import supports_resource
from apps.integrations.tests.test_ads_standard_sync import ctx

pytestmark = pytest.mark.django_db


@pytest.fixture
def gmv(ctx, monkeypatch):
    # Synthetic-only approval boundary; business snapshots and receipts remain real DB writes.
    from apps.integrations.models import PlatformIntegrationConfig, authorization_service_write
    with authorization_service_write():
        PlatformIntegrationConfig.objects.filter(pk=ctx.config.pk).update(environment='production')
    ctx.config.refresh_from_db()
    ctx.job.integration_config = ctx.config
    ctx.job.resource_type = 'gmv_max_report'
    ctx.job.sync_scope = {'execution_mode': 'live_readonly', 'gmv_max': {'actor_id': ctx.actor.pk},
                         'schedule': {'interval_minutes': 60, 'timezone': 'UTC', 'catch_up': 'skip'}}
    ctx.job.schedule_type = 'interval'
    ctx.job.save()
    from apps.integrations.models import marketplace_identity_key, marketplace_store_binding_key
    with authorization_service_write():
        shop_config = PlatformIntegrationConfig.objects.create(tenant=ctx.tenant, created_by=ctx.actor,
            platform='tiktok', account_alias='Synthetic Shop', environment='production')
        identity = marketplace_identity_key('tiktok', 'US', 'SYNTHETIC-SHOP')
        ctx.auth = MarketplaceStoreAuthorization.objects.create(tenant=ctx.tenant, store=ctx.stores[0],
            integration_config=shop_config, platform='tiktok', region='US', platform_store_id='SYNTHETIC-SHOP',
            platform_identity_key=identity, active_platform_identity_key=identity,
            active_store_binding_key=marketplace_store_binding_key(ctx.tenant.pk, 'tiktok', ctx.stores[0].pk),
            merchant_subject_id='synthetic-merchant', shop_cipher='synthetic-shop-cipher',
            credential_id='cre_'+'f'*32, token_id='tok_'+'f'*32,
            status='active', created_by=ctx.actor, updated_by=ctx.actor)
    monkeypatch.setattr(gmv_max_job, 'user_has_integration_permission', lambda *a: True)
    monkeypatch.setattr(gmv_max_job, 'mapping_allowed', lambda *a: True)
    return ctx


def test_model_and_database_accept_gmv_mapping_but_reject_unbound_subject(ctx):
    ctx.job.resource_type = 'gmv_max_report'
    ctx.job.full_clean(); ctx.job.save()
    assert supports_resource('tiktok', 'gmv_max_report', 'live_readonly')
    assert 'gmv_max_report' in SyncJob.ResourceType.values
    with pytest.raises(IntegrityError), transaction.atomic():
        SyncJob.objects.filter(pk=ctx.job.pk).update(ads_mapping=None)
    ctx.job.ads_mapping = None
    with pytest.raises(ModelValidationError):
        ctx.job.clean()


def test_factory_and_mapping_loader_use_gmv_adapter(gmv):
    assert isinstance(get_adapter_for_config(gmv.config, 'gmv_max_report'), TikTokGmvMaxAdapter)
    assert ads_sync.load_mapping(gmv.job).pk == gmv.mappings[0].pk
    gmv.job.store_authorization = gmv.auth
    with pytest.raises(ValidationError):
        ads_sync.load_mapping(gmv.job)


def test_scheduler_does_not_replace_gmv_plan_with_basic_ads_scope(gmv, monkeypatch):
    now = timezone.now()
    SyncJob.objects.filter(pk=gmv.job.pk).update(next_run_at=now-timedelta(seconds=5))
    resolve = Mock(side_effect=AssertionError('GMV must not use basic Ads query bounds'))
    monkeypatch.setattr(ads_sync, 'resolve_scope', resolve)
    enqueue = Mock()
    result = scheduler.dispatch_due_jobs(enqueue, now=now, maintenance=False, resource_type='gmv_max_report')
    assert result['dispatched'] == 1
    dispatch = gmv.job.schedule_dispatches.get()
    assert 'ads_scope' not in dispatch.schedule_snapshot
    enqueue.assert_called_once_with(gmv.job.pk, f'scheduled:{gmv.job.pk}:{dispatch.pk}')
    resolve.assert_not_called()


@pytest.fixture
def official(gmv, monkeypatch):
    from apps.integrations import gmv_max_sync
    calls = []
    def request(self, method, url, **kwargs):
        path = urlparse(url).path; query = parse_qs(urlparse(url).query)
        calls.append((path, query))
        if path.endswith('/advertiser/info/'):
            data = {'list': [{'advertiser_id': gmv.mappings[0].advertiser_id, 'currency': 'USD', 'timezone': 'UTC'}]}
        elif path.endswith('/store/list/'):
            data = {'store_list': [{'store_id': gmv.auth.platform_store_id, 'store_authorized_bc_id': '8',
                'is_gmv_max_available': True, 'exclusive_authorized_advertiser_info': {'advertiser_id': gmv.mappings[0].advertiser_id}}]}
        elif path.endswith('/exclusive_authorization/get/'):
            data = {'advertiser_id': gmv.mappings[0].advertiser_id, 'store_id': gmv.auth.platform_store_id,
                    'authorization_status': 'EFFECTIVE'}
        else:
            assert path == gmv_max_sync.REPORT_PATH
            data = {'page_info': {'page': 1, 'page_size': 100, 'total_page': 1, 'total_number': 1},
                    'list': [{'dimensions': {'campaign_id': '123'}, 'metrics': {'cost': '10', 'orders': '2', 'gross_revenue': '20'}}]}
        return SimpleNamespace(status_code=200, json=lambda: {'code': 0, 'data': data})
    monkeypatch.setattr(gmv_max_sync.pilot.PlatformHttpClient, 'request', request)
    monkeypatch.setattr(gmv_max_sync, 'user_has_integration_permission', lambda *a: True)
    monkeypatch.setattr(gmv_max_sync, 'mapping_allowed', lambda *a: True)
    monkeypatch.setattr(gmv_max_sync, 'lock_runtime_approval', lambda: None)
    from apps.integrations import credential_coordination
    monkeypatch.setattr(credential_coordination, 'defer_queued_for_refresh', lambda *a, **kw: None)
    return calls


def test_scheduled_worker_commits_same_day_receipts_and_next_run_has_fresh_cursor(gmv, official, monkeypatch):
    from apps.integrations.tasks import run_readonly_sync_job
    from apps.integrations.models import SyncCheckpoint, SyncRun, SharedAdvertisingRawPayload
    now = timezone.now().replace(hour=3, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(timezone, 'now', lambda: now)
    checkpoint = SyncCheckpoint.objects.create(tenant=gmv.tenant, sync_job=gmv.job,
        cursor_json={'default': 'gmv:old-run:1'}, version=1)
    original_scope = gmv.job.sync_scope
    for index in range(2):
        SyncJob.objects.filter(pk=gmv.job.pk).update(next_run_at=now-timedelta(seconds=1))
        deliveries = []
        assert scheduler.dispatch_due_jobs(lambda *a: deliveries.append(a), now=now,
            maintenance=False, resource_type='gmv_max_report')['dispatched'] == 1
        result = run_readonly_sync_job.run(*deliveries[0])
        run = SyncRun.objects.get(pk=result['run_id'])
        assert run.status == 'success', run.masked_error_message
        plan = run.masked_log['runtime_budget']['resolved_scope']['gmv_max_plan']
        receipts = CollectionUnitReceipt.objects.filter(sync_run=run)
        assert sorted(receipts.values_list('result__date', flat=True)) == plan['days']
        assert receipts.count() == (2 if index == 0 else 1)
        assert run.masked_log['checkpoint']['advanced'] is False
        before = len(official)
        run_readonly_sync_job.run(*deliveries[0])
        assert len(official) == before
        now += timedelta(hours=1)
    assert SyncCursor.objects.filter(sync_job=gmv.job, cursor_key__startswith='gmv:').count() == 2
    assert SharedAdvertisingRawPayload.objects.filter(tenant=gmv.tenant).count() == 2
    checkpoint.refresh_from_db(); gmv.job.refresh_from_db()
    assert checkpoint.cursor_json == {'default': 'gmv:old-run:1'} and checkpoint.version == 1
    assert gmv.job.sync_scope == original_scope


def test_model_refuses_mixed_and_cross_tenant_subjects(gmv):
    gmv.job.store_authorization = gmv.auth
    with pytest.raises(ModelValidationError):
        gmv.job.clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        SyncJob.objects.filter(pk=gmv.job.pk).update(store_authorization=gmv.auth)
    gmv.job.store_authorization = None
    gmv.job.tenant_id = 99999
    with pytest.raises(ModelValidationError):
        gmv.job.clean()


def test_api_creates_only_disabled_manual_gmv_job_and_preserves_existing_scope(gmv):
    from apps.integrations.serializers import SyncJobSerializer
    from apps.integrations.views import _set_job_scope
    before = SyncJob.objects.get(pk=gmv.job.pk).sync_scope
    data = {'integration_config_id': gmv.config.pk, 'ads_mapping_id': gmv.mappings[1].pk,
            'resource_type': 'gmv_max_report', 'schedule_type': 'manual', 'is_enabled': False}
    serializer = SyncJobSerializer(data=data, context={'request': SimpleNamespace(user=gmv.actor)})
    assert serializer.is_valid(), serializer.errors
    created = serializer.save(tenant=gmv.tenant)
    assert created.is_enabled is False and created.schedule_type == 'manual'
    assert created.sync_scope == {'execution_mode': 'live_readonly', 'gmv_max': {'actor_id': gmv.actor.pk}}
    rejected = SyncJobSerializer(data={**data, 'is_enabled': True}, context={'request': SimpleNamespace(user=gmv.actor)})
    assert not rejected.is_valid()
    with pytest.raises(ValidationError):
        _set_job_scope(gmv.job, {'lookback_days': 7})
    _set_job_scope(gmv.job, {'interval_minutes': 120})
    assert gmv.job.sync_scope['gmv_max'] == before['gmv_max']
    assert 'query' not in gmv.job.sync_scope
    # A preview is in memory only; no existing job policy or mapping has changed.
    assert SyncJob.objects.get(pk=gmv.job.pk).sync_scope == before


def test_missing_mapping_and_shop_permission_are_rejected(gmv, monkeypatch):
    from apps.integrations.serializers import SyncJobSerializer
    context = {'request': SimpleNamespace(user=gmv.actor)}
    data = {'integration_config_id': gmv.config.pk, 'resource_type': 'gmv_max_report', 'is_enabled': False}
    assert not SyncJobSerializer(data=data, context=context).is_valid()
    monkeypatch.setattr('apps.permissions.services.user_has_integration_permission', lambda *a: False)
    assert not SyncJobSerializer(data={**data, 'ads_mapping_id': gmv.mappings[1].pk}, context=context).is_valid()


def test_lease_wait_across_midnight_resumes_frozen_days_without_recollecting_receipt(gmv, official, monkeypatch):
    from apps.integrations.tasks import run_readonly_sync_job
    from apps.integrations.models import SyncRun
    real_collect = gmv_max_job.run_day
    attempts = []
    def collect(**kwargs):
        attempts.append(kwargs['day'])
        if len(attempts) == 2:
            raise ads_sync.AdsLeaseBusy('synthetic lease contention')
        return real_collect(**kwargs)
    monkeypatch.setattr(gmv_max_job, 'run_day', collect)
    now = timezone.now().replace(hour=23, minute=59, second=0, microsecond=0)
    monkeypatch.setattr(timezone, 'now', lambda: now)
    SyncJob.objects.filter(pk=gmv.job.pk).update(schedule_type='daily')
    first = run_readonly_sync_job.run(gmv.job.pk, 'synthetic-midnight')
    run = SyncRun.objects.get(pk=first['run_id'])
    assert run.status == 'queued' and run.error_code == 'ADS_LEASE_BUSY'
    plan = run.masked_log['runtime_budget']['resolved_scope']['gmv_max_plan']
    assert CollectionUnitReceipt.objects.filter(sync_run=run).count() == 1
    sequence = run.masked_log['runtime_budget']['sequence']
    now += timedelta(minutes=2)
    second = run_readonly_sync_job.run(gmv.job.pk, 'synthetic-midnight', sequence)
    run.refresh_from_db()
    assert second['run_id'] == run.pk and run.status == 'success', run.masked_error_message
    assert run.masked_log['runtime_budget']['resolved_scope']['gmv_max_plan'] == plan
    assert sorted(CollectionUnitReceipt.objects.filter(sync_run=run).values_list('result__date', flat=True)) == plan['days']
    reports = [q['start_date'][0] for path, q in official if path.endswith('/report/get/')]
    assert reports == plan['days']


def test_real_worker_rejected_business_response_keeps_diagnostic_and_no_receipt(gmv, official, monkeypatch):
    from apps.integrations import gmv_max_sync
    from apps.integrations.tasks import run_readonly_sync_job
    from apps.integrations.models import SyncRun, SharedAdvertisingRawPayload
    original = gmv_max_sync.pilot.PlatformHttpClient.request
    def rejected(self, method, url, **kwargs):
        if urlparse(url).path == gmv_max_sync.REPORT_PATH:
            return SimpleNamespace(status_code=200, json=lambda: {'code': 40001, 'message': 'SYNTHETIC_PRIVATE_WIRE_TEXT'})
        return original(self, method, url, **kwargs)
    monkeypatch.setattr(gmv_max_sync.pilot.PlatformHttpClient, 'request', rejected)
    result = run_readonly_sync_job.run(gmv.job.pk, 'synthetic-business-rejected')
    run = SyncRun.objects.get(pk=result['run_id'])
    assert run.status == 'failed' and run.error_code == 'gmv_max_business_rejected'
    assert run.masked_log['gmv_max_failure']['stage'] == 'report'
    assert run.masked_log['gmv_max_failure']['platform_error_code'] == '40001'
    assert 'SYNTHETIC_PRIVATE_WIRE_TEXT' not in str(run.masked_log) + run.masked_error_message
    assert not CollectionUnitReceipt.objects.filter(sync_run=run).exists()
    assert not SharedAdvertisingRawPayload.objects.filter(tenant=gmv.tenant).exists()


def test_frozen_plan_and_expected_shop_identity_cannot_be_rebound(gmv, official):
    from apps.integrations import gmv_max_sync
    adapter = get_adapter_for_config(gmv.config, 'gmv_max_report')
    adapter.validate_configuration(gmv.job)
    plan = adapter.scope['gmv_max_plan']
    gmv.job._frozen_sync_scope = {'gmv_max_plan': {**plan, 'mapping_id': gmv.mappings[1].pk}}
    with pytest.raises(ValidationError, match='GMV_MAX_SOURCE_CHANGED'):
        adapter.validate_configuration(gmv.job)
    with pytest.raises(ValidationError, match='Shop authorization changed'):
        gmv_max_sync.run_day(actor=gmv.actor, mapping_id=gmv.mappings[0].pk,
            day=timezone.now().date()-timedelta(days=1), commit=True,
            expected_shop_authorization_id=gmv.auth.pk+1)
    assert not official


def test_manual_enqueue_preserves_gmv_plan_not_basic_ads_scope(gmv, official, monkeypatch):
    from apps.integrations.tasks import run_readonly_sync_job
    from apps.integrations.models import SyncRun
    basic = Mock(side_effect=AssertionError('manual GMV must not resolve BASIC Ads scope'))
    monkeypatch.setattr(ads_sync, 'resolve_scope', basic)
    sync_services.enqueue_sync_run(gmv.job, 'test-manual-gmv-plan')
    result = run_readonly_sync_job.run(gmv.job.pk, 'test-manual-gmv-plan')
    run = SyncRun.objects.get(pk=result['run_id'])
    assert run.status == 'success', run.masked_error_message
    assert 'gmv_max_plan' in run.masked_log['runtime_budget']['resolved_scope']
    basic.assert_not_called()


@pytest.mark.parametrize('status,retry_after,expected_requests', [(401, None, 1), (429, 300, 1), (503, None, 3)])
def test_worker_does_not_stack_generic_retries_on_upstream_budget(gmv, official, monkeypatch, status, retry_after, expected_requests):
    from functools import partial
    from apps.integrations import gmv_max_sync
    from apps.integrations.tasks import run_readonly_sync_job
    from apps.integrations.models import SyncRun
    from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_PROVIDER_ERROR, OAUTH_AUTH_REJECTED, OAUTH_RATE_LIMITED
    original = gmv_max_sync.pilot.PlatformHttpClient.request
    requests, waits = [], []
    def rejected(self, method, url, **kwargs):
        if urlparse(url).path == gmv_max_sync.REPORT_PATH:
            requests.append(True)
            error = OAuthFlowError(OAUTH_AUTH_REJECTED if status == 401 else OAUTH_RATE_LIMITED if status == 429 else OAUTH_PROVIDER_ERROR, 'SYNTHETIC_PRIVATE')
            error.http_status = status
            if retry_after is not None:error.retry_after = retry_after
            raise error
        return original(self, method, url, **kwargs)
    monkeypatch.setattr(gmv_max_sync.pilot.PlatformHttpClient, 'request', rejected)
    monkeypatch.setattr(gmv_max_sync, 'bounded_official_get', partial(gmv_max_sync.bounded_official_get, wait=waits.append))
    result = run_readonly_sync_job.run(gmv.job.pk, 'test-upstream-budget-'+str(status))
    run = SyncRun.objects.get(pk=result['run_id'])
    assert run.status == 'failed' and run.retry_count == 0
    assert len(requests) == expected_requests
    assert waits == ([1, 2] if status == 503 else [])
    assert not CollectionUnitReceipt.objects.filter(sync_run=run).exists()
