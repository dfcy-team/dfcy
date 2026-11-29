from types import SimpleNamespace

import pytest
from rest_framework.exceptions import ValidationError

from apps.sales_management.warehouse_orders import WAREHOUSE_INTEGRITY_CODES, warehouse_validation_code, utc_time


@pytest.mark.parametrize('value', ['2026-02-30T12:00:00Z', '2026-01-01T25:00:00Z', 'not-a-date'])
def test_invalid_warehouse_time_has_safe_reason_code(value):
    with pytest.raises(ValidationError) as caught:
        utc_time(value)
    assert warehouse_validation_code(caught.value) == 'warehouse_time_invalid'


def test_valid_warehouse_time_keeps_utc_conversion():
    assert utc_time('2026-11-29T12:00:00+08:00') == '2026-11-29T04:00:00+00:00'
    assert utc_time(None) is None


@pytest.mark.parametrize('code', sorted(WAREHOUSE_INTEGRITY_CODES))
def test_drf_singleton_error_preserves_only_whitelisted_local_code(code):
    assert warehouse_validation_code(ValidationError('SYNTHETIC-PRIVATE-UPSTREAM', code=code)) == code
    assert warehouse_validation_code(SimpleNamespace(get_codes=lambda: {'field': [code]})) == code


@pytest.mark.parametrize('codes', [[], {}, ['warehouse_time_invalid', 'warehouse_items_invalid'],
    ['SYNTHETIC-PRIVATE-UPSTREAM'], 'SYNTHETIC-PRIVATE-UPSTREAM', [['unknown']],
    {'field': ['warehouse_time_invalid'], 'other': ['warehouse_items_invalid']}])
def test_ambiguous_or_untrusted_error_codes_fall_back_without_provider_text(codes):
    assert warehouse_validation_code(SimpleNamespace(get_codes=lambda: codes)) == 'warehouse_response_invalid'


def test_recursive_error_container_is_bounded_and_never_stringified():
    codes = [];codes.append(codes)
    assert warehouse_validation_code(SimpleNamespace(get_codes=lambda: codes)) == 'warehouse_response_invalid'
