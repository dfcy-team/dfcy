from datetime import timedelta

import pytest
from django.utils import timezone

from apps.integrations.models import TikTokAdsAdvertiserMapping
from apps.reports.models import TikTokWeeklyCaptureRun
from apps.tenants.models import Tenant
from tests.test_tiktok_subject_access import _base, _client, _config, _marketplace_authorization, _store

URL = '/api/internal/integrations/workspace/'
FILTERS = {'mode': 'sync-runs', 'projection': 'list', 'record_source': 'tiktok_weekly',
           'resource_type': 'tiktok_weekly_capture'}


def _unit(kind, subject_id, status, **extra):
    return dict(kind=kind, subject_id=subject_id, date='2026-11-30', status=status, **extra)


@pytest.mark.django_db
def test_workspace_shows_only_real_visible_weekly_receipts():
    tenant, user, platform, store, _ads, mapping = _base()
    hidden = _store(tenant, platform, code='HIDDEN')
    shop = _config(tenant, user, api_type='marketplace', alias='TikTok Shop')
    _marketplace_authorization(tenant, user, store, shop)
    now = timezone.now()
    run = TikTokWeeklyCaptureRun.objects.create(
        tenant=tenant, started_at=now, schedule_date=now.date(), status='partial', finished_at=now,
        units=[_unit('products', store.pk, 'completed'), _unit('commission', store.pk, 'partial'),
               _unit('advertising', mapping.pk, 'failed', reason='advertising_report_page_limit'),
               _unit('products', hidden.pk, 'failed', reason='private-other-store')])
    other = Tenant.objects.create(code='weekly-other-tenant', name='Other tenant')
    TikTokWeeklyCaptureRun.objects.create(tenant=other, started_at=now, schedule_date=now.date(),
                                         units=[_unit('products', store.pk, 'failed')])
    client = _client(user)
    response = client.get(URL, {**FILTERS, 'page': 99, 'page_size': 2})
    assert response.status_code == 200
    data = response.json()['data']
    assert data['pagination'] == {'page': 2, 'page_size': 2, 'total': 3, 'page_count': 2}
    assert [(r['kind'], r['status'], r['error_code']) for r in data['results']] == [
        ('advertising', 'failed', 'advertising_report_page_limit')]
    assert data['results'][0]['run_id'] == f'tk-weekly-{run.pk}'
    assert 'sync_job_id' not in data['results'][0]
    assert {s['value'] for s in data['options']['subjects']} == {f'store:{store.pk}'}
    selected = client.get(URL, {**FILTERS, 'status': 'partial', 'subject_key': f'store:{store.pk}'})
    assert [r['kind'] for r in selected.json()['data']['results']] == ['commission']
    assert TikTokWeeklyCaptureRun.objects.count() == 2


@pytest.mark.django_db
def test_workspace_never_relabels_old_advertiser_receipts_or_exposes_unclassified_errors():
    tenant, user, _platform, store, _ads, mapping = _base()
    shop = _config(tenant, user, api_type='marketplace', alias='TikTok Shop')
    _marketplace_authorization(tenant, user, store, shop)
    now = timezone.now()
    TikTokWeeklyCaptureRun.objects.create(
        tenant=tenant, started_at=now, schedule_date=now.date(), status='partial',
        units=[_unit('advertising', mapping.pk, 'saved'),
               _unit('products', store.pk, 'failed', reason='unclassified-secret-provider-message'),
               _unit('commission', store.pk, 'running')])
    TikTokAdsAdvertiserMapping.objects.filter(pk=mapping.pk).update(updated_at=now + timedelta(seconds=1))
    response = _client(user).get(URL, FILTERS)
    assert response.status_code == 200
    assert [(r['kind'], r['status'], r['error_code']) for r in response.json()['data']['results']] == [
        ('products', 'failed', 'collection_failed'), ('commission', 'unknown', '')]
    assert b'unclassified-secret-provider-message' not in response.content
