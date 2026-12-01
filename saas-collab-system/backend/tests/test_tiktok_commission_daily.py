from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.db import OperationalError

from apps.influencers.tiktok_shop_dataset import AFFILIATE_CONTRACT_VERSION, AFFILIATE_COUNT_UNIT, DatasetError
from apps.reports import tiktok_commission_daily as daily
from apps.reports.models import TikTokCommissionDaySnapshot
from tests.test_sales_realtime_board import _fixture

DAY = date(2026, 11, 23)


def capture(store_id, *, amount='12.34', missing=0, verified=True):
    return {
        'store_id': store_id, 'start_date': str(DAY), 'end_date': str(DAY), 'pages': 1,
        'coverage': {'version': AFFILIATE_CONTRACT_VERSION, 'count_unit': AFFILIATE_COUNT_UNIT,
                     'status': 'complete', 'pagination_exhausted': verified, **dict.fromkeys(daily.COUNT_KEYS, 1)},
        'product_commission_rows': [{'product_id': '123', 'date': str(DAY), 'currency': 'PHP',
                                     'product_commission': amount, 'missing_amount_rows': missing, 'sku_rows': 1}],
        'rows': [],
    }


@pytest.mark.django_db
def test_daily_snapshot_is_idempotent_and_never_clobbered_by_partial_data():
    actor, _, _, store, *_ = _fixture('daily-commission')
    auth = SimpleNamespace(store=store, store_id=store.pk)
    common = dict(actor=actor, store_id=store.pk, day=DAY)
    with patch.multiple(daily, resolve_export_scope=lambda *args: ([auth], []), fingerprint=lambda _: 'binding',
                        check_user_permission=lambda *args: True, _scope_matches_store=lambda *args: True,
                        lock_sources=lambda _: None), patch.object(daily, 'fetch_fixed_commission') as collect:
        collect.return_value = capture(store.pk)
        assert daily.run_day(**common)['status'] == 'dry_run'
        assert not TikTokCommissionDaySnapshot.objects.exists()

        def mismatch(payload, complete, currency):
            assert payload['products']['123']['product_commission'] == '12.34'
            assert complete and currency == 'PHP'
            raise DatasetError('historical_reference_mismatch')

        with pytest.raises(DatasetError, match='historical_reference_mismatch'):
            daily.run_day(**common, apply=True, verify_reference=mismatch)
        assert not TikTokCommissionDaySnapshot.objects.exists()
        assert daily.run_day(**common, apply=True)['status'] == 'saved'
        assert daily.run_day(**common, apply=True)['status'] == 'unchanged'
        collect.return_value = capture(store.pk, amount=None, missing=1)
        assert daily.run_day(**common, apply=True)['status'] == 'retained_previous'
        collect.return_value = capture(store.pk, verified=False)
        with pytest.raises(DatasetError, match='coverage_unverified'):
            daily.run_day(**common, apply=True)
    saved = TikTokCommissionDaySnapshot.objects.get()
    assert saved.amount_complete and saved.business_date == DAY
    assert saved.metrics['products']['123']['product_commission'] == '12.34'
    assert saved.metrics['products']['123']['est_fixed_fee'] == '0'


@pytest.mark.django_db
def test_historical_verified_metric_cannot_be_lost_to_other_partial_capture():
    actor, _, _, store, *_ = _fixture('historical-verified-commission')
    auth = SimpleNamespace(store=store, store_id=store.pk)
    common = dict(actor=actor, store_id=store.pk, day=DAY, apply=True)
    with patch.multiple(daily, resolve_export_scope=lambda *args: ([auth], []), fingerprint=lambda _: 'binding',
                        check_user_permission=lambda *args: True, _scope_matches_store=lambda *args: True,
                        lock_sources=lambda _: None), patch.object(daily, 'fetch_fixed_commission') as collect:
        collect.return_value = capture(store.pk)
        status = daily.run_day(**common, verify_reference=lambda *_: {'product_commission'})
        assert status['status'] == 'saved' and not status['amount_complete']
        assert status['reference_confirmed_metrics'] == ['product_commission']
        assert daily.run_day(**common, verify_reference=lambda *_: {'est_fixed_fee'})['status'] == 'retained_previous'
        assert daily.run_day(**common, verify_reference=lambda *_: {
            'product_commission', 'est_fixed_fee',
        })['status'] == 'saved'
    saved = TikTokCommissionDaySnapshot.objects.get()
    assert saved.amount_complete and set(saved.metrics['reference_confirmed_metrics']) == {'product_commission', 'est_fixed_fee'}


@pytest.mark.django_db(transaction=True)
def test_commission_lock_timeout_retries_only_the_verified_write():
    actor, _, _, store, *_ = _fixture('commission-lock-timeout')
    auth = SimpleNamespace(store=store, store_id=store.pk)
    lock_sources = Mock(side_effect=[OperationalError(1205, 'fixture lock wait'), None])
    verify = Mock(return_value={'product_commission'})
    with patch.multiple(daily, resolve_export_scope=lambda *args: ([auth], []), fingerprint=lambda _: 'binding',
                        check_user_permission=lambda *args: True, _scope_matches_store=lambda *args: True,
                        lock_sources=lock_sources), \
         patch.object(daily, 'fetch_fixed_commission', return_value=capture(store.pk)) as collect, \
         patch.object(daily, 'sleep') as pause:
        result = daily.run_day(actor=actor, store_id=store.pk, day=DAY, apply=True, verify_reference=verify)
    assert result['status'] == 'saved' and result['reference_confirmed_metrics'] == ['product_commission']
    assert collect.call_count == verify.call_count == 1
    assert lock_sources.call_count == 2
    pause.assert_called_once_with(2)
    assert TikTokCommissionDaySnapshot.objects.filter(store=store, business_date=DAY).count() == 1
