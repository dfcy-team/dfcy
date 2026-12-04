"""Compare historical API facts against exact, same-currency legacy day references."""
from decimal import Decimal, DecimalException

COMMISSION_METRICS = {'product_commission', 'est_fixed_fee'}
COMMISSION_FIELDS = (('ordinary', 'product_commission'), ('fixed', 'est_fixed_fee'))

class HistoricalReferenceMismatch(ValueError):
    pass


def _money(value):
    try:
        result = Decimal(str(value))
    except (DecimalException, TypeError, ValueError):
        raise HistoricalReferenceMismatch('historical_reference_amount_missing') from None
    if not result.is_finite():
        raise HistoricalReferenceMismatch('historical_reference_amount_missing')
    return result


def _counted(row):
    return (type(row.get('rows')) is int and type(row.get('with_amount')) is int
            and 0 < row['rows'] == row['with_amount'])


def verify_commission_day(reference, payload, complete, currency):
    if not complete:
        raise HistoricalReferenceMismatch('historical_commission_api_incomplete')
    for legacy_key, api_key in COMMISSION_FIELDS:
        old = reference.get(legacy_key) or {}
        money = old.get('amount') or {}
        if not _counted(old) or money.get('currency') != currency:
            raise HistoricalReferenceMismatch('historical_commission_reference_incomplete')
        expected = _money(money.get('amount'))
        actual = sum((_money(row.get(api_key)) for row in payload['products'].values()), Decimal(0))
        if actual != expected:
            raise HistoricalReferenceMismatch('historical_commission_amount_mismatch')


def verified_commission_metrics(reference, payload, currency):
    """Only complete, matching metrics may be published from historical evidence."""
    confirmed = set()
    for legacy_key, api_key in COMMISSION_FIELDS:
        old = reference.get(legacy_key) or {}
        money = old.get('amount') or {}
        rows = payload['products'].values()
        if (not _counted(old) or money.get('currency') != currency
                or any(row.get(api_key + '_missing_rows', 0) != 0 for row in rows)):
            continue
        try:
            expected = _money(money.get('amount'))
            actual = sum((_money(row.get(api_key)) for row in rows), Decimal(0))
        except HistoricalReferenceMismatch:
            continue
        if actual == expected:
            confirmed.add(api_key)
    if not confirmed:
        raise HistoricalReferenceMismatch('historical_commission_no_verified_metrics')
    return frozenset(confirmed)


def verify_advertising_day(reference, capture):
    for kind in ('creative', 'live'):
        legacy_rows = reference.get(kind) or []
        if len(legacy_rows) != 1 or not _counted(legacy_rows[0]):
            raise HistoricalReferenceMismatch('historical_advertising_reference_incomplete')
        old = legacy_rows[0]
        expected = _money(old['amount'])
        # The legacy source sometimes stores a currency-less zero marker.
        if old['currency'] != capture['currency'] and not (old['currency'] == '' and expected == 0):
            raise HistoricalReferenceMismatch('historical_advertising_currency_mismatch')
        actual = sum((_money(row['cost']) for row in capture[kind]), Decimal(0))
        if actual != expected:
            raise HistoricalReferenceMismatch('historical_advertising_amount_mismatch')
