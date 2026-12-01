"""One-mapping, one-day detail reconciliation, separate from the daily Ads job."""
import json
import re
from datetime import timedelta
from time import sleep
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import gmv_max_sync as g
from .gmv_max_relationship import verify_pair

FORMATS = {
    'creative': ('campaign_id', 'item_group_id', 'item_id'),
    'live': ('campaign_id', 'room_id', 'stat_time_day'),
}
METRICS = ('cost', 'orders', 'gross_revenue')
PAGE_SIZE = 1000
MAX_PAGES = 3


def _id(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9]{1,32}', value) is not None


def complete_rows(pages):
    if not pages:
        raise ValidationError('GMV Max detail has no page evidence.')
    expected = None
    for number, page in enumerate(pages, 1):
        info, rows = page.get('page_info'), page.get('list')
        if not isinstance(info, dict) or not isinstance(rows, list):
            raise ValidationError('GMV Max detail has no valid page evidence.')
        if any(type(info.get(key)) is not int for key in ('page', 'page_size', 'total_number', 'total_page')):
            raise ValidationError('GMV Max detail pagination is invalid.')
        count = info['total_number']
        page_count = info['total_page']
        valid_page_count = page_count == len(pages) or (count == 0 and page_count == 0)
        if (count < 0 or expected not in (None, count) or info['page'] != number
                or info['page_size'] != PAGE_SIZE or not valid_page_count
                or len(pages) != max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
                or len(rows) != min(PAGE_SIZE, count - (number - 1) * PAGE_SIZE)):
            raise ValidationError('GMV Max detail pages are incomplete or changed.')
        expected = count
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError('GMV Max detail row is invalid.')
            yield row


def project_detail(pages, *, kind, day, filters, currency):
    dimensions = FORMATS[kind]
    local_day = day.isoformat()
    rows_by_key = {}
    out_of_scope = 0
    for row in complete_rows(pages):
        dims, metrics = row.get('dimensions'), row.get('metrics')
        if not isinstance(dims, dict) or not isinstance(metrics, dict):
            raise ValidationError('GMV Max detail row is invalid.')
        if any(dims.get(k) != value for k, value in filters.items()):
            out_of_scope += 1
            continue
        key = tuple(dims.get(k) for k in dimensions)
        if not all(_id(v) for v in key[:2]):
            raise ValidationError('GMV Max detail identity is invalid.')
        if kind == 'live' and key[2] in (local_day, local_day + ' 00:00:00'):
            key = (*key[:2], local_day)
        # TikTok uses -1 for the product card, not a video ID.
        elif kind != 'creative' or not (_id(key[2]) or key[2] == '-1'):
            raise ValidationError('GMV Max detail identity is invalid.')
        if metrics.get('currency') not in (None, currency):
            raise ValidationError('GMV Max detail currency differs from the advertiser currency.')
        amounts = {k: g.decimal_value(metrics.get(k)) for k in METRICS}
        if amounts['orders'] != amounts['orders'].to_integral_value():
            raise ValidationError('GMV Max detail order count is not integral.')
        if key in rows_by_key and rows_by_key[key] != amounts:
            raise ValidationError('GMV Max detail has conflicting duplicate identities.')
        rows_by_key[key] = amounts
    return {
        'pages': len(pages),
        'out_of_scope_rows': out_of_scope,
        'rows': [{**dict(zip(dimensions, key)), **{k: str(v) for k, v in amounts.items()}}
                 for key, amounts in sorted(rows_by_key.items())],
    }


def verified_reader(*, actor, mapping_id, day, max_requests):
    def load(*, lock=False):
        actor.refresh_from_db()
        mappings = g.TikTokAdsAdvertiserMapping.objects
        if lock:
            mappings = mappings.select_for_update()
        mapping = mappings.select_related(
            'store__platform', 'integration_config', 'tenant').get(pk=mapping_id, tenant_id=actor.tenant_id)
        if (not actor.is_active or not g.user_has_integration_permission(actor, 'integrations.store.authorize')
                or not g.mapping_allowed(actor, mapping, 'integrations.store.authorize')):
            raise PermissionDenied('Ads detail mapping is outside the access scope.')
        return mapping

    mapping = load()
    frozen = g._mapping_snapshot(mapping)
    auth = g.shop_authorization(mapping)
    shop_identity = auth.pk, auth.platform_store_id, auth.updated_at
    today = timezone.now().astimezone(ZoneInfo(mapping.timezone)).date()
    if not today - timedelta(days=30) <= day < today:
        raise ValidationError('Use one completed advertiser-local day in the last 30 days.')
    token = g.pilot.get_custody_backend().retrieve_access_token(mapping.token_id)
    http = g.pilot.PlatformHttpClient()

    def guard(*, lock=False):
        if lock:
            g.lock_runtime_approval()
        current = load(lock=lock)
        identity = g.shop_authorization(current, lock=lock)
        if (g._mapping_snapshot(current, lock=lock) != frozen
                or (identity.pk, identity.platform_store_id, identity.updated_at) != shop_identity):
            raise ValidationError('GMV Max detail approval or binding changed.')
        if g.TikTokAdsSyncLease.objects.filter(
            tenant_id=mapping.tenant_id, lease_expires_at__gt=timezone.now()
        ).exists():
            raise ValidationError('Ads collection is active; detail trial stopped.')

    requests_left = max_requests

    def get(path, params):
        nonlocal requests_left
        if requests_left < 1:
            raise ValidationError('GMV Max request budget exceeded; no complete day produced.',
                                  code='gmv_max_request_limit')
        requests_left -= 1
        sleep(2)
        guard()
        endpoint = 'account' if path == g.pilot.INFO_PATH else 'report' if path == g.REPORT_PATH else 'relationship'
        response = http.request('GET', g.pilot.HOST + path + '?' + urlencode(params),
                                headers={'Access-Token': token}, retry=False, connect_timeout=5,
                                read_timeout=10, diagnostic_platform='tiktok_ads')
        return g.official_response(response, endpoint)

    accounts = get(g.pilot.INFO_PATH, {'advertiser_ids': json.dumps([mapping.advertiser_id])}).get('list', [])
    if (len(accounts) != 1 or str(accounts[0].get('advertiser_id')) != mapping.advertiser_id
            or accounts[0].get('currency') != mapping.currency
            or g.account_timezone(accounts[0]) != mapping.timezone):
        raise ValidationError('Advertiser identity, currency or timezone mismatch.')
    if verify_pair(get, mapping.advertiser_id, auth.platform_store_id)['relationship_status'] != 'current_verified':
        raise ValidationError('GMV Max store identity and exclusive advertiser are not verified.')
    return mapping, auth, guard, get


def report_pages(mapping, auth, day, get, *, dimensions, metrics, filtering=None, max_pages=MAX_PAGES):
    params = {'advertiser_id': mapping.advertiser_id, 'store_ids': json.dumps([auth.platform_store_id]),
              'dimensions': json.dumps(dimensions), 'metrics': json.dumps(metrics), 'page_size': PAGE_SIZE,
              'start_date': day.isoformat(), 'end_date': day.isoformat()}
    if filtering is not None:
        params['filtering'] = json.dumps(filtering)
    pages = [get(g.REPORT_PATH, dict(params, page=1))]
    count = (pages[0].get('page_info') or {}).get('total_page')
    if type(count) is not int or count < 0:
        raise ValidationError('GMV Max detail pagination is invalid.')
    if count > max_pages:
        raise ValidationError('GMV Max detail page budget exceeded.', code='gmv_max_report_page_limit')
    for page in range(2, count + 1):
        pages.append(get(g.REPORT_PATH, dict(params, page=page)))
    return pages


def read_day(*, actor, mapping_id, day, kind, campaign_id, product_id=None):
    if (kind not in FORMATS or not _id(campaign_id)
            or (kind == 'creative' and not _id(product_id)) or (kind == 'live' and product_id is not None)):
        raise ValidationError('Choose one campaign and, for creative, one product.')
    mapping, auth, guard, get = verified_reader(actor=actor, mapping_id=mapping_id, day=day, max_requests=12)
    scope = {'campaign_id': campaign_id}
    filtering = {'campaign_ids': [campaign_id]}
    if kind == 'creative':
        scope['item_group_id'] = product_id
        filtering['item_group_ids'] = [product_id]
    pages = report_pages(mapping, auth, day, get, dimensions=FORMATS[kind], metrics=METRICS, filtering=filtering)
    guard()
    return {'mapping_id': mapping.pk, 'store_id': mapping.store_id, 'currency': mapping.currency,
            'date': day.isoformat(), 'kind': kind,
            **project_detail(pages, kind=kind, day=day, filters=scope, currency=mapping.currency)}
