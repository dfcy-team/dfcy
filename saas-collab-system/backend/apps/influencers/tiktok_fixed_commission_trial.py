"""Read-only, bounded fixed-commission reconciliation for the legacy weekly report."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from time import sleep
from zoneinfo import ZoneInfo

from django.utils import timezone

from .tiktok_shop_dataset import DatasetError, TikTokDatasetClient, _money, _number, _text, validate_window

PATH = '/affiliate_seller/202410/orders/search'
COMPONENTS = ('estimated_paid_commission', 'estimated_paid_partner_commission')
PRODUCT_COMPONENTS = ('estimated_paid_commission', 'estimated_paid_shop_ads_commission')


def summarize_fixed_commission(rows, zone, currency):
    buckets = defaultdict(lambda: {'amount': None, 'sku_rows': 0, 'missing_amount_rows': 0,
                                   'missing_partner_rows': 0})
    for row in rows:
        if row['commission_model'].casefold() != 'fixed commission':
            continue
        day = datetime.fromtimestamp(row['create_time'], zone).date().isoformat()
        bucket = buckets[(day, row['product_id'])]
        bucket['sku_rows'] += 1
        amounts = []
        for index, field in enumerate(COMPONENTS):
            money = row[field]
            if money['amount'] is not None:
                if money['currency'] != currency:
                    raise DatasetError('fixed_commission_currency_mismatch')
                amounts.append(Decimal(money['amount']))
            elif index == 1:
                bucket['missing_partner_rows'] += 1
        if amounts:
            bucket['amount'] = (bucket['amount'] or Decimal('0')) + sum(amounts)
        else:
            bucket['missing_amount_rows'] += 1
    return [{'date': day, 'product_id': pid, 'currency': currency, **bucket,
             'amount': str(bucket['amount']) if bucket['amount'] is not None else None}
            for (day, pid), bucket in sorted(buckets.items())]


def summarize_product_commission(rows, zone, currency):
    """Mirror the legacy product-detail metric, without treating missing amounts as zero."""
    buckets = defaultdict(lambda: {'product_commission': None, 'sku_rows': 0, 'missing_amount_rows': 0})
    for row in rows:
        day = datetime.fromtimestamp(row['create_time'], zone).date().isoformat()
        bucket = buckets[(day, row['product_id'])]
        bucket['sku_rows'] += 1
        amounts = []
        for field in PRODUCT_COMPONENTS:
            money = row[field]
            if money['amount'] is not None:
                if money['currency'] != currency:
                    raise DatasetError('product_commission_currency_mismatch')
                amounts.append(Decimal(money['amount']))
        if amounts:
            bucket['product_commission'] = (bucket['product_commission'] or Decimal('0')) + sum(amounts)
        else:
            bucket['missing_amount_rows'] += 1
    return [{'date': day, 'product_id': pid, 'currency': currency, **bucket,
             'product_commission': str(bucket['product_commission']) if bucket['product_commission'] is not None else None}
            for (day, pid), bucket in sorted(buckets.items())]


def fetch_fixed_commission(auth, start, end, *, guard, max_pages=10, verify_counts=False):
    zone = ZoneInfo(auth.store.timezone)
    start, end = validate_window(start, end, today=timezone.now().astimezone(zone).date())
    begin = int(datetime.combine(start, time.min, tzinfo=zone).timestamp())
    finish = int(datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone).timestamp())
    if type(max_pages) is not int or not 1 <= max_pages <= 20:
        raise DatasetError('fixed_commission_page_limit')

    class TrialClient(TikTokDatasetClient):
        def _request(self, path, **kwargs):
            if path == PATH:
                sleep(2)
            guard()
            return super()._request(path, **kwargs)

    def project(order, sku):
        ts = _number(order.get('create_time'), integer=True)
        if ts is None or not begin <= ts < finish:
            raise DatasetError('fixed_commission_date_outside_window')
        row = {key: _text(sku.get(key), 160) for key in
               ('sku_id', 'product_id', 'creator_username', 'content_id', 'commission_model')}
        row.update(create_time=ts, order_id=_text(order.get('id'), 160))
        for field in PRODUCT_COMPONENTS:
            row[field] = _money(sku.get(field))
        if row['commission_model'].casefold() == 'fixed commission':
            row['estimated_paid_partner_commission'] = _money(sku.get('estimated_paid_partner_commission'))
        return row

    client = TrialClient(auth.integration_config, auth)
    client.strict_affiliate_contract = verify_counts
    client._require_scope('seller.affiliate_collaboration.read')
    client.verify_shop()
    rows, pages = client.collect_pages(PATH, 'orders', query={}, sku_total=True, max_pages=max_pages,
                                      body={'create_time_ge': begin, 'create_time_lt': finish}, project=project)
    guard()
    return {'store_id': auth.store_id, 'start_date': str(start), 'end_date': str(end), 'pages': pages,
            'coverage': client.last_page_summary,
            'rows': summarize_fixed_commission(rows, zone, auth.store.currency),
            'product_commission_rows': summarize_product_commission(rows, zone, auth.store.currency)}
