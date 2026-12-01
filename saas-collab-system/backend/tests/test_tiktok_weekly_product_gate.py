import io
import json
from datetime import date

import pytest

from apps.influencers.tiktok_product_sync import DatasetError
from apps.influencers.tiktok_weekly_product_gate import load_gate

START, END = date(2026, 11, 16), date(2026, 11, 17)
ZERO = {'amount': '0.00', 'currency': 'PHP'}


def gate(**overrides):
    reference = {'tenant_id': 1, 'store_id': 2, 'start_date': str(START), 'end_date_exclusive': str(END),
                 'currency': 'PHP', 'products': [{'product_id': '123', 'gmv': ZERO, 'items_sold': 0,
                                                 'seller_video_attributed_gmv': ZERO}], **overrides}
    return load_gate(io.BytesIO(json.dumps(reference).encode()), tenant_id=1, store_id=2, start=START, end=END)


def test_exact_product_reference_distinguishes_missing_from_confirmed_zero():
    candidate = {'123': {'gmv': ZERO, 'items_sold': 0, 'seller_video_performance': {'attributed_gmv': ZERO}}}
    verify = gate()
    verify(candidate, 'PHP')
    with pytest.raises(DatasetError, match='product_coverage_mismatch'):
        verify({}, 'PHP')
    candidate['123'].pop('seller_video_performance')
    with pytest.raises(DatasetError, match='video_attribution_mismatch'):
        verify(candidate, 'PHP')
    candidate['123']['items_sold'] = 1
    with pytest.raises(DatasetError, match='sales_mismatch'):
        verify(candidate, 'PHP')


def test_reference_scope_does_not_allow_other_tenant_or_exclusive_date():
    for mismatch in ({'tenant_id': 2}, {'end_date_exclusive': str(START)}, {'store_id': '2'}):
        with pytest.raises(DatasetError, match='scope_mismatch'):
            gate(**mismatch)
