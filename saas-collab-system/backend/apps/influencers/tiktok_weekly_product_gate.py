"""Optional exact-scope reference check for manual product snapshot import."""
import json
from decimal import Decimal

from .tiktok_product_sync import DatasetError, _metric, _money

MAX_REFERENCE_BYTES = 8 * 1024 * 1024


def _value(money, currency):
    value = _money(money)
    if value is None:
        return None
    if value['currency'] != currency:
        raise DatasetError('weekly_reference_currency_mismatch')
    return Decimal(value['amount'])


def load_gate(stream, *, tenant_id, store_id, start, end):
    raw = stream.read(MAX_REFERENCE_BYTES + 1)
    if len(raw) > MAX_REFERENCE_BYTES:
        raise DatasetError('weekly_reference_file_too_large')
    try:
        ref = json.loads(raw)
    except (UnicodeError, ValueError):
        raise DatasetError('weekly_reference_invalid_json') from None
    if (not isinstance(ref, dict) or type(ref.get('tenant_id')) is not int
            or type(ref.get('store_id')) is not int or ref.get('tenant_id') != tenant_id
            or ref.get('store_id') != store_id or ref.get('start_date') != str(start)
            or ref.get('end_date_exclusive') != str(end)):
        raise DatasetError('weekly_reference_scope_mismatch')
    currency = ref.get('currency')
    rows = ref.get('products')
    if (not isinstance(currency, str) or len(currency) != 3 or not currency.isascii()
            or not currency.isalpha() or not currency.isupper() or not isinstance(rows, list)
            or not 1 <= len(rows) <= 10000):
        raise DatasetError('weekly_reference_invalid_rows')
    expected = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DatasetError('weekly_reference_invalid_rows')
        pid = row.get('product_id')
        if (not isinstance(pid, str) or not 1 <= len(pid) <= 20 or not pid.isascii()
                or not pid.isdecimal() or pid in expected):
            raise DatasetError('weekly_reference_invalid_product_identity')
        gmv = _value(row.get('gmv'), currency)
        sold = _metric(row.get('items_sold'), integer=True)
        if gmv is None or sold is None:
            raise DatasetError('weekly_reference_missing_sales')
        expected[pid] = (gmv, sold, 'seller_video_attributed_gmv' in row,
                         _value(row.get('seller_video_attributed_gmv'), currency))

    def verify(products, store_currency):
        if currency != store_currency:
            raise DatasetError('weekly_reference_currency_mismatch')
        if set(products) != set(expected):
            raise DatasetError('weekly_reference_product_coverage_mismatch')
        for pid, (gmv, sold, require_video, video_gmv) in expected.items():
            metrics = products[pid]
            if (_value(metrics.get('gmv'), currency), metrics.get('items_sold')) != (gmv, sold):
                raise DatasetError('weekly_reference_sales_mismatch')
            if require_video:
                video = _value((metrics.get('seller_video_performance') or {}).get('attributed_gmv'), currency)
                if video != video_gmv:
                    raise DatasetError('weekly_reference_video_attribution_mismatch')

    return verify
