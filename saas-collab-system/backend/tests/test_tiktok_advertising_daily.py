from datetime import date
from unittest.mock import Mock, patch

import pytest
from django.db import OperationalError
from rest_framework.exceptions import ValidationError

from apps.integrations.models import TikTokAdsAdvertiserMapping
from apps.reports import tiktok_advertising_daily as daily
from apps.reports.models import TikTokAdvertisingDaySnapshot
from tests.test_gmv_campaign_api import campaign_scope  # noqa: F401

DAY = date(2026, 11, 23)


@pytest.mark.django_db
def test_advertiser_day_is_idempotent_and_does_not_move_a_historical_binding(campaign_scope):
    actor, tenant, store, config, _ = campaign_scope
    mapping = TikTokAdsAdvertiserMapping.objects.create(
        tenant=tenant, store=store, integration_config=config, advertiser_id='123',
        token_id='tok_' + '1' * 32, currency='USD', timezone='Asia/Manila', enabled=True,
    )
    evidence = {'mapping_id': mapping.pk, 'store_id': store.pk, 'date': str(DAY), 'currency': 'USD',
                'campaign_count': 1, 'cost': '7.30', 'detail_cost': '7.28', 'unallocated_cost': '0.02',
                'creative': [{'item_group_id': '99', 'cost': '7.28'}], 'live': [], 'status': 'spend_reconciled_with_gap',
                'timezone': 'Asia/Manila', 'external_shop_id': '444', 'advertiser_id': '123'}
    guard = Mock()

    def collect(*, commit, **kwargs):
        return commit(evidence, guard) if commit else evidence

    args = dict(actor=actor, mapping_id=mapping.pk, day=DAY)
    with patch.object(daily, 'collect_advertiser_day', side_effect=collect):
        assert daily.run_day(**args)['storage_status'] == 'dry_run'
        assert not TikTokAdvertisingDaySnapshot.objects.exists()

        def mismatch(capture):
            assert capture['creative'][0]['cost'] == '7.28'
            raise ValidationError('Historical advertising amount mismatch.')

        with pytest.raises(ValidationError, match='Historical advertising amount mismatch'):
            daily.run_day(**args, apply=True, verify_reference=mismatch)
        assert not TikTokAdvertisingDaySnapshot.objects.exists()
        guard.assert_not_called()
        assert daily.run_day(**args, apply=True)['storage_status'] == 'saved'
        assert daily.run_day(**args, apply=True)['storage_status'] == 'unchanged'
        evidence['external_shop_id'] = '555'
        with pytest.raises(ValidationError, match='historical identity'):
            daily.run_day(**args, apply=True)
    guard.assert_called_with(lock=True)
    saved = TikTokAdvertisingDaySnapshot.objects.get(mapping=mapping)
    assert saved.external_shop_id == '444' and saved.metrics['unallocated_cost'] == '0.02'
    assert saved.report_totals['product_costs'] == {'99': '7.28'}


@pytest.mark.django_db(transaction=True)
def test_lock_timeout_retries_only_the_approved_write(campaign_scope):
    actor, tenant, store, config, _ = campaign_scope
    mapping = TikTokAdsAdvertiserMapping.objects.create(
        tenant=tenant, store=store, integration_config=config, advertiser_id='123',
        token_id='tok_' + '1' * 32, currency='USD', timezone='Asia/Manila', enabled=True,
    )
    evidence = {'mapping_id': mapping.pk, 'store_id': store.pk, 'date': str(DAY), 'currency': 'USD',
                'campaign_count': 1, 'cost': '7.28', 'detail_cost': '7.28', 'unallocated_cost': '0',
                'creative': [{'item_group_id': '99', 'cost': '7.28'}], 'live': [], 'status': 'spend_reconciled',
                'timezone': 'Asia/Manila', 'external_shop_id': '444', 'advertiser_id': '123'}
    guard = Mock(side_effect=[OperationalError(1205, 'fixture lock wait'), None])
    verify = Mock()
    with patch.object(daily, 'collect_advertiser_day',
                      side_effect=lambda *, commit, **kw: commit(evidence, guard)) as collect, \
         patch.object(daily, 'sleep') as pause:
        assert daily.run_day(actor=actor, mapping_id=mapping.pk, day=DAY, apply=True,
                             verify_reference=verify)['storage_status'] == 'saved'
    assert collect.call_count == verify.call_count == 1
    assert guard.call_count == 2
    pause.assert_called_once_with(2)
    assert TikTokAdvertisingDaySnapshot.objects.filter(mapping=mapping, business_date=DAY).count() == 1
