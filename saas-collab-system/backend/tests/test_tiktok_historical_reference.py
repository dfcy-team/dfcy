from copy import deepcopy

import pytest

from apps.reports.tiktok_historical_reference import (
    HistoricalReferenceMismatch, verified_commission_metrics, verify_advertising_day, verify_commission_day,
)


def test_historical_commission_rejects_missing_even_if_visible_amount_matches():
    reference = {
        'ordinary': {'rows': 3, 'with_amount': 3, 'amount': {'currency': 'MYR', 'amount': '9.99'}},
        'fixed': {'rows': 3, 'with_amount': 3, 'amount': {'currency': 'MYR', 'amount': '0.00'}},
    }
    payload = {'products': {'10': {'product_commission': '9.99', 'est_fixed_fee': '0'}}}
    verify_commission_day(reference, payload, True, 'MYR')
    with pytest.raises(HistoricalReferenceMismatch, match='api_incomplete'):
        verify_commission_day(reference, payload, False, 'MYR')
    partial = deepcopy(reference)
    partial['fixed']['with_amount'] = 2
    with pytest.raises(HistoricalReferenceMismatch, match='reference_incomplete'):
        verify_commission_day(partial, payload, True, 'MYR')
    assert verified_commission_metrics(partial, payload, 'MYR') == {'product_commission'}
    assert verified_commission_metrics(reference, payload, 'MYR') == {'product_commission', 'est_fixed_fee'}
    payload['products']['10']['est_fixed_fee_missing_rows'] = 1
    assert verified_commission_metrics(reference, payload, 'MYR') == {'product_commission'}


def test_historical_advertising_does_not_offset_creative_and_live_differences():
    reference = {
        'creative': [{'currency': 'USD', 'rows': 2, 'with_amount': 2, 'amount': '7.28'}],
        'live': [{'currency': '', 'rows': 1, 'with_amount': 1, 'amount': '0'}],
    }
    capture = {'currency': 'USD', 'creative': [{'cost': '7.28'}], 'live': []}
    verify_advertising_day(reference, capture)
    offset = {'currency': 'USD', 'creative': [{'cost': '7.27'}], 'live': [{'cost': '0.01'}]}
    with pytest.raises(HistoricalReferenceMismatch, match='amount_mismatch'):
        verify_advertising_day(reference, offset)
    with pytest.raises(HistoricalReferenceMismatch, match='reference_incomplete'):
        verify_advertising_day({'creative': reference['creative']}, capture)
