import json
from datetime import date, datetime
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.exceptions import ValidationError

from apps.integrations.models import TikTokAdsAdvertiserMapping
from apps.reports.management.commands import run_tiktok_weekly_capture as command
from apps.reports import tiktok_weekly_capture as capture
from apps.reports.models import TikTokAdvertisingDaySnapshot, TikTokWeeklyCaptureRun
from tests.test_gmv_campaign_api import campaign_scope  # noqa: F401
from tests.test_sales_realtime_board import _fixture


def test_plan_requires_explicit_unique_scope():
    with pytest.raises(ValueError):
        capture.parse_plan('{"actor_id": 1, "tenant_id": 1, "store_ids": [2, 2], "mapping_ids": [3]}')
    assert capture.parse_plan('{"actor_id": 1, "tenant_id": 1, "store_ids": [2], "mapping_ids": [3]}')['mapping_ids'] == [3]


@pytest.mark.parametrize(('code', 'reason'), [
    ('gmv_max_report_page_limit', 'advertising_report_page_limit'),
    ('gmv_max_request_limit', 'request_budget_exceeded'),
])
def test_advertising_limits_produce_distinct_safe_receipts(code, reason):
    assert capture._safe_failure(ValidationError('provider detail not retained', code=code)) == reason


@pytest.mark.django_db
def test_capture_is_serial_daily_and_records_partial_scope(settings):
    settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = True
    actor, tenant, _, store, *_ = _fixture('tk-scheduler')
    mapping = SimpleNamespace(pk=10, timezone='Asia/Bangkok')
    plan = {'tenant_id': tenant.pk, 'actor_id': actor.pk, 'store_ids': [store.pk], 'mapping_ids': [10]}
    now = datetime(2026, 12, 2, 3, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    products = Mock(return_value={'status': 'completed'})
    ads = Mock(side_effect=[{'status': 'spend_reconciled_with_gap', 'storage_status': 'saved'},
                            {'status': 'spend_reconciled', 'storage_status': 'unchanged'}])
    commission = Mock(return_value={'status': 'saved', 'amount_complete': True})
    with patch.multiple(capture, _subjects=lambda _: ([store], [mapping]), run_window=products,
                        commission_day=commission, advertising_day=ads, sleep=lambda _: None):
        assert capture.execute_capture(plan, now=now)['status'] == 'partial'
        assert capture.execute_capture(plan, now=now)['status'] == 'already_attempted'
    run = TikTokWeeklyCaptureRun.objects.get(tenant=tenant)
    assert [(r['kind'], r['date']) for r in run.units] == [
        ('products', '2026-12-01'), ('commission', '2026-12-01'), ('advertising', '2026-11-30'),
        ('products', '2026-11-30'), ('commission', '2026-11-30'), ('advertising', '2026-11-29'),
    ]
    assert run.units[2]['status'] == 'partial' and run.units[5]['status'] == 'unchanged'
    assert products.call_count == ads.call_count == commission.call_count == 2
    assert products.call_args.kwargs['preserve_previous'] is True


@pytest.mark.django_db
def test_capture_does_not_refetch_a_verified_advertiser_day(settings, campaign_scope):
    settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = True
    actor, tenant, store, config, _ = campaign_scope
    mapping = TikTokAdsAdvertiserMapping.objects.create(
        tenant=tenant, store=store, integration_config=config, advertiser_id='123',
        token_id='tok_' + '1' * 32, currency='USD', timezone='Asia/Bangkok', enabled=True,
    )
    plan = {'tenant_id': tenant.pk, 'actor_id': actor.pk, 'store_ids': [store.pk], 'mapping_ids': [mapping.pk]}
    now = datetime(2026, 12, 2, 0, 10, tzinfo=ZoneInfo('Asia/Shanghai'))
    for day, status in ((28, 'spend_reconciled'), (29, 'spend_reconciled_with_gap')):
        TikTokAdvertisingDaySnapshot.objects.create(
            store=store, mapping=mapping, business_date=date(2026, 11, day), observed_at=now,
            external_shop_id='444', advertiser_id='123', currency='USD', timezone='Asia/Bangkok',
            payload_hash='test', report_totals={'campaign_cost': '4.00'},
            metrics={'schema': 'tiktok-advertising-details-day-v1', 'status': status},
        )
    assert not capture._has_complete_ad_snapshot(tenant.pk + 1000, mapping.pk, date(2026, 11, 28))
    ads = Mock(return_value={'status': 'spend_reconciled', 'storage_status': 'saved'})
    with patch.multiple(capture, _subjects=lambda _: ([store], [mapping]),
                        run_window=Mock(return_value={'status': 'completed'}),
                        commission_day=Mock(return_value={'status': 'saved'}), advertising_day=ads,
                        sleep=lambda _: None):
        assert capture.execute_capture(plan, now=now)['status'] == 'success'
    receipts = [r for r in TikTokWeeklyCaptureRun.objects.get(tenant=tenant).units if r['kind'] == 'advertising']
    assert [(r['date'], r['status']) for r in receipts] == [('2026-11-29', 'saved'), ('2026-11-28', 'already_verified')]
    ads.assert_called_once()
    assert ads.call_args.kwargs['day'].isoformat() == '2026-11-29'


def test_disabled_task_cannot_consume_scope(settings):
    settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = False
    with patch.object(capture, 'execute_capture') as executor:
        assert capture.run_capture() == {'status': 'disabled'}
        executor.assert_not_called()


@pytest.mark.django_db
def test_isolated_capture_command_validates_scope_without_dispatching(settings):
    actor, tenant, _, store, *_ = _fixture('tk-scheduler-command')
    settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = False
    settings.TIKTOK_WEEKLY_CAPTURE_PLAN = json.dumps(
        {'tenant_id': tenant.pk, 'actor_id': actor.pk, 'store_ids': [store.pk], 'mapping_ids': [10]},
    )
    with patch.object(command, '_subjects', return_value=([store], [10])), \
         patch.object(command, 'run_capture') as executor:
        output = StringIO()
        call_command('run_tiktok_weekly_capture', '--check-scope', stdout=output)
        assert json.loads(output.getvalue()) == {'status': 'scope_valid', 'stores': 1, 'mappings': 1, 'enabled': False}
        with pytest.raises(CommandError, match='disabled'):
            call_command('run_tiktok_weekly_capture', '--run')
        executor.assert_not_called()
        settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = True
        executor.return_value = {'status': 'success'}
        call_command('run_tiktok_weekly_capture', '--run', stdout=StringIO())
        executor.assert_called_once_with()
    assert not TikTokWeeklyCaptureRun.objects.filter(tenant=tenant).exists()
