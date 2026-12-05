import pytest
from apps.integrations.adapters import PlatformAdapter
from apps.integrations import sync_services
from apps.integrations.gmv_max_errors import GmvMaxUpstreamError
from apps.integrations.models import SyncJob
from apps.integrations.tests.test_ads_standard_sync import ctx


@pytest.mark.django_db
@pytest.mark.parametrize('resource,expected', [('gmv_max_report', 'gmv_max_business_rejected'),
                                             ('advertising_report', 'MAX_RETRY_EXCEEDED')])
def test_failure_record_keeps_classification_without_changing_retry_policy(ctx, monkeypatch, resource, expected):
    # The synthetic adapter isolates scheduler persistence, not platform authorization.
    monkeypatch.setattr(sync_services, 'require_sync_read_capability', lambda *a, **kw: None)
    SyncJob.objects.filter(pk=ctx.job.pk).update(resource_type=resource, max_retry_count=1)
    ctx.job.refresh_from_db()
    original_scope = ctx.job.sync_scope
    original_mapping = ctx.job.ads_mapping_id

    class Rejected(PlatformAdapter):
        execution_mode = 'live_readonly'
        scope = {}
        calls = 0
        def fetch_page(self, *args):
            self.calls += 1
            raise GmvMaxUpstreamError('business_rejected', 'report', 200, 40001)
        def release(self):
            pass

    adapter = Rejected()
    delays = []
    run, _ = sync_services.run_sync_job(ctx.job, adapter=adapter, idempotency_key='synthetic-rejected', retry_wait=delays.append)
    run.refresh_from_db(); ctx.job.refresh_from_db()
    assert run.status == 'failed' and run.error_code == expected
    expected_retries = 0 if resource == 'gmv_max_report' else 1
    assert adapter.calls == expected_retries + 1
    assert run.retry_count == expected_retries and len(delays) == expected_retries
    if resource == 'gmv_max_report':
        assert run.masked_log['gmv_max_failure'] == {'category': 'business_rejected', 'stage': 'report',
                                                   'http_status': 200, 'platform_error_code': '40001'}
    else:
        assert 'gmv_max_failure' not in run.masked_log
    assert ctx.job.sync_scope == original_scope and ctx.job.ads_mapping_id == original_mapping
    assert ctx.job.is_enabled and ctx.job.max_retry_count == 1
