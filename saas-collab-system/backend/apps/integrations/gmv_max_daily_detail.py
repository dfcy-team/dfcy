"""Collect active GMV Max details for an authorized advertiser day."""
from decimal import Decimal

from rest_framework.exceptions import ValidationError

from . import gmv_max_sync as g
from .gmv_max_detail_trial import (
    FORMATS, METRICS, _id, complete_rows, project_detail, report_pages, verified_reader,
)

CAMPAIGN_INFO = '/open_api/v1.3/campaign/gmv_max/info/'


def _cost_by_dimension(pages, key, currency, *, campaign=None):
    result = {}
    for row in complete_rows(pages):
        dims, metrics = row.get('dimensions'), row.get('metrics')
        if not isinstance(dims, dict) or not isinstance(metrics, dict):
            raise ValidationError('GMV Max spend scope row is invalid.')
        value = dims.get(key)
        if not _id(value) or value in result or (campaign and dims.get('campaign_id') != campaign):
            raise ValidationError('GMV Max spend scope identity is out of scope or duplicated.')
        if metrics.get('currency') not in (None, currency):
            raise ValidationError('GMV Max spend scope currency mismatch.')
        result[value] = tuple(g.decimal_value(metrics.get(field)) for field in METRICS)
    return result


def collect_details(*, day, currency, fetch_report, fetch_campaign_type):
    """Only emit a complete day when child spend exactly reconciles with every parent."""
    campaigns = _cost_by_dimension(fetch_report(('campaign_id',), METRICS), 'campaign_id', currency)
    result = {'creative': [], 'live': []}

    def detail(kind, campaign, expected, product=None):
        filters = {'campaign_id': campaign}
        where = {'campaign_ids': [campaign]}
        if product is not None:
            filters['item_group_id'] = product
            where['item_group_ids'] = [product]
        projected = project_detail(fetch_report(FORMATS[kind], METRICS, where), kind=kind, day=day,
                                   filters=filters, currency=currency)
        if (not projected['rows'] or projected['out_of_scope_rows']
                or sum((Decimal(r['cost']) for r in projected['rows']), Decimal(0)) != expected):
            raise ValidationError('GMV Max detail spend does not reconcile to the parent scope.')
        result[kind].extend(projected['rows'])

    for campaign, values in sorted(campaigns.items()):
        if not any(values):
            continue
        cost = values[0]
        kind = fetch_campaign_type(campaign)
        if kind == 'LIVE':
            detail('live', campaign, cost)
        elif kind == 'PRODUCT':
            items = _cost_by_dimension(
                fetch_report(('campaign_id', 'item_group_id'), METRICS, {'campaign_ids': [campaign]}),
                'item_group_id', currency, campaign=campaign,
            )
            if sum((v[0] for v in items.values()), Decimal(0)) != cost or not items:
                raise ValidationError('GMV Max product spend does not reconcile to the campaign.')
            for product, item_values in sorted(items.items()):
                if any(item_values):
                    detail('creative', campaign, item_values[0], product)
        else:
            raise ValidationError('GMV Max spend-bearing campaign type is unknown.')
    return {'status': 'spend_reconciled', 'campaign_count': len(campaigns),
            'cost': str(sum((v[0] for v in campaigns.values()), Decimal(0))), **result}


def collect_advertiser_day(*, actor, mapping_id, day, max_requests=30):
    if type(max_requests) is not int or not 5 <= max_requests <= 80:
        raise ValidationError('GMV Max request budget must be between 5 and 80.')
    mapping, auth, guard, get = verified_reader(actor=actor, mapping_id=mapping_id,
                                                day=day, max_requests=max_requests)

    def fetch_report(dimensions, metrics, filtering=None):
        return report_pages(mapping, auth, day, get, dimensions=dimensions, metrics=metrics, filtering=filtering)

    def fetch_campaign_type(campaign):
        info = get(CAMPAIGN_INFO, {'advertiser_id': mapping.advertiser_id, 'campaign_id': campaign})
        if str(info.get('campaign_id')) != campaign:
            raise ValidationError('GMV Max campaign detail identity mismatch.')
        return info.get('shopping_ads_type')

    result = collect_details(day=day, currency=mapping.currency, fetch_report=fetch_report,
                             fetch_campaign_type=fetch_campaign_type)
    guard()
    return {'mapping_id': mapping.pk, 'store_id': mapping.store_id, 'date': day.isoformat(),
            'currency': mapping.currency, 'timezone': mapping.timezone, **result}
