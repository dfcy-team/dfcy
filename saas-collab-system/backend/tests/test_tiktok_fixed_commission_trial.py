from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from apps.influencers.tiktok_fixed_commission_trial import (
    COMPONENTS, summarize_fixed_commission, summarize_product_commission,
)
from apps.influencers.tiktok_shop_dataset import DatasetError

ZONE = ZoneInfo('Asia/Bangkok')
TS = int(datetime(2026, 11, 23, 0, 30, tzinfo=ZONE).timestamp())


def row(seller, partner, model='Fixed Commission', currency='THB'):
    return {'create_time': TS, 'product_id': '123', 'commission_model': model,
            **{key: {'amount': amount, 'currency': currency} for key, amount in zip(COMPONENTS, (seller, partner))}}


def test_fixed_fee_sums_available_components_in_shop_local_day():
    values = summarize_fixed_commission([row('1.20', '0.30'), row('0', None), row('200', '40', 'Standard Commission')],
                                        ZONE, 'THB')
    assert values == [{'date': '2026-11-23', 'product_id': '123', 'currency': 'THB', 'amount': '1.50',
                       'sku_rows': 2, 'missing_amount_rows': 0, 'missing_partner_rows': 1}]


def test_fixed_fee_does_not_turn_missing_into_zero_or_mix_currencies():
    assert summarize_fixed_commission([row(None, None)], ZONE, 'THB')[0]['amount'] is None
    with pytest.raises(DatasetError, match='fixed_commission_currency_mismatch'):
        summarize_fixed_commission([row('2', None, currency='PHP')], ZONE, 'THB')


def test_product_commission_counts_shop_ads_not_partner_and_includes_standard_orders():
    fixed = row('2.00', '99.00')
    fixed['estimated_paid_shop_ads_commission'] = {'amount': '1.20', 'currency': 'THB'}
    standard = row('3.00', None, 'Standard Commission')
    standard['estimated_paid_shop_ads_commission'] = {'amount': None, 'currency': None}
    unknown = row(None, None, 'Standard Commission')
    unknown['estimated_paid_shop_ads_commission'] = {'amount': None, 'currency': None}
    result = summarize_product_commission([fixed, standard, unknown], ZONE, 'THB')
    assert result == [{'date': '2026-11-23', 'product_id': '123', 'currency': 'THB',
                       'product_commission': '6.20', 'sku_rows': 3, 'missing_amount_rows': 1}]
