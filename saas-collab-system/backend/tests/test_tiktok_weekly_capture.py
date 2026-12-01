from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest

from apps.reports import tiktok_weekly_capture as capture
from apps.reports.models import TikTokWeeklyCaptureRun
from tests.test_sales_realtime_board import _fixture


def test_plan_requires_explicit_unique_scope():
    with pytest.raises(ValueError):
        capture.parse_plan('{"actor_id": 1, "tenant_id": 1, "store_ids": [2, 2], "mapping_ids": [3]}')
    assert capture.parse_plan('{"actor_id": 1, "tenant_id": 1, "store_ids": [2], "mapping_ids": [3]}')['mapping_ids'] == [3]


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
    assert len(run.units) == 6 and all(r['date'] in ('2026-11-30', '2026-12-01') for r in run.units)
    assert run.units[2]['status'] == 'partial' and run.units[5]['status'] == 'unchanged'
    assert products.call_count == ads.call_count == commission.call_count == 2
    assert products.call_args.kwargs['preserve_previous'] is True


def test_disabled_task_cannot_consume_scope(settings):
    settings.TIKTOK_WEEKLY_CAPTURE_ENABLED = False
    with patch.object(capture, 'execute_capture') as executor:
        assert capture.run_capture() == {'status': 'disabled'}
        executor.assert_not_called()
