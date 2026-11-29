"""Single-day GMV Max evidence ingestion, separate from BASIC spend and reports."""
import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError, PermissionDenied
from apps.permissions.services import user_has_integration_permission

from . import tiktok_ads_pilot as pilot
from .ads_subject import mapping_allowed
from .ads_sync import validate_mapping, snapshot, lock_runtime_approval
from .models import (TikTokAdsAdvertiserMapping, MarketplaceStoreAuthorization,
                     SharedAdvertisingRawPayload, IntegrationAuditLog, TikTokAdsSyncLease)
from .tiktok_ads_oauth import account_timezone
from .production_settings import runtime_snapshot_scope

STORE_PATH = '/open_api/v1.3/gmv_max/store/list/'
REPORT_PATH = '/open_api/v1.3/gmv_max/report/get/'
PAGE_SIZE = 100


def _mapping_snapshot(mapping, *, lock=False):
    # Start fresh at every guard, then share configuration only within that guard.
    with runtime_snapshot_scope():
        return snapshot(mapping, validate_mapping(mapping, lock=lock))


def decimal_value(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValidationError('GMV Max metric is unknown or not an exact decimal.')
    if not re.fullmatch(r'\d{1,14}(?:\.\d{1,6})?', str(value)):
        raise ValidationError('GMV Max metric is missing, negative or outside precision.')
    return Decimal(str(value))


def summarize(pages):
    ids, cost, revenue, orders = set(), Decimal(0), Decimal(0), 0
    expected = None
    if not pages or len(pages) > 100:
        raise ValidationError('GMV Max report pages are absent or exceed the bound.')
    for number, data in enumerate(pages, 1):
        info, rows = data.get('page_info'), data.get('list')
        if not isinstance(info, dict) or not isinstance(rows, list):
            raise ValidationError('GMV Max report structure is invalid.')
        if any(type(info.get(k)) is not int for k in ('page','page_size','total_page','total_number')):
            raise ValidationError('GMV Max pagination requires integer evidence.')
        count, total_pages = info['total_number'], info['total_page']
        if (count == 0 and total_pages == 0 and len(pages) == 1
                and info['page'] == 1 and info['page_size'] == PAGE_SIZE and not rows):
            continue
        if (count < 0 or total_pages != max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
                or info['page'] != number or info['page_size'] != PAGE_SIZE
                or total_pages != len(pages) or expected not in (None, count)
                or len(rows) != min(PAGE_SIZE, count - (number - 1) * PAGE_SIZE)):
            raise ValidationError('GMV Max pagination is incomplete or changed.')
        expected = count
        for row in rows:
            dims, metrics = row.get('dimensions', {}), row.get('metrics', {})
            campaign = dims.get('campaign_id')
            if not isinstance(campaign, str) or not campaign.isdigit() or campaign in ids:
                raise ValidationError('GMV Max campaign identity is missing or duplicated.')
            ids.add(campaign)
            cost += decimal_value(metrics.get('cost'))
            revenue += decimal_value(metrics.get('gross_revenue'))
            n = decimal_value(metrics.get('orders'))
            if n != n.to_integral_value():
                raise ValidationError('GMV Max order count is not integral.')
            orders += int(n)
    if not ids:
        return {'campaign_count': 0, 'cost': None, 'gross_revenue': None,
                'orders': None, 'collection_status': 'no_data'}
    return {'campaign_count': len(ids), 'cost': str(cost),
            'gross_revenue': str(revenue), 'orders': orders}


def shop_authorization(mapping, *, lock=False):
    q = MarketplaceStoreAuthorization.objects
    if lock:
        q = q.select_for_update()
    rows = list(q.filter(tenant_id=mapping.tenant_id, store_id=mapping.store_id,
        platform='tiktok', status='active', revoked_at__isnull=True))
    if len(rows) != 1 or not rows[0].platform_store_id:
        raise ValidationError('GMV Max requires one active real Shop identity.')
    if rows[0].expires_at and rows[0].expires_at <= timezone.now():
        raise ValidationError('Shop authorization has expired.')
    return rows[0]


def bounded_official_get(request, guard, endpoint, sleeper):
    """Preserve three attempts and at most three seconds of cumulative sleep."""
    from .oauth_errors import OAuthFlowError
    waited = 0
    for attempt in range(3):
        # Cancellation, tenant/Shop scope and the lease are rechecked before
        # every actual request, not only before the first attempt.
        guard()
        try:
            return official_response(request(), endpoint)
        except OAuthFlowError as exc:
            status = getattr(exc, 'http_status', None)
            if type(status) is not int:
                status = None
            delay = 2 ** attempt
            if status == 429:
                value = getattr(exc, 'retry_after', None)
                delay = value if type(value) in (int, float) and 0 <= value <= 3 else 4
            if status not in {429, 502, 503, 504} or attempt == 2 or delay > 3 - waited:
                kind = 'rate_limited' if status == 429 else 'transient' if status in {502, 503, 504} else 'http_rejected'
                safe_status = status if type(status) is int and 100 <= status <= 599 else 0
                safe_endpoint = endpoint if endpoint in {'account', 'report', 'relationship'} else 'relationship'
                raise ValidationError(f'GMV_MAX_OFFICIAL:{safe_endpoint}:{kind}:http={safe_status}:code=unknown', code='gmv_max_' + kind) from None
            sleeper(delay)
            waited += delay


def official_response(response, endpoint):
    """Reject malformed official evidence without retaining response text."""
    endpoint = endpoint if endpoint in {'account', 'report', 'relationship'} else 'relationship'
    status = response.status_code
    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = None
    code = payload.get('code') if isinstance(payload, dict) else None
    numeric_code = str(code) if (type(code) is int and -999999999999 <= code <= 999999999999
        or isinstance(code, str) and code.isascii() and code.isdigit() and len(code) <= 12) else 'unknown'
    if type(status) is not int or status != 200:
        kind = 'rate_limited' if status == 429 else 'transient' if status in {502, 503, 504} else 'http_rejected'
    elif not isinstance(payload, dict):
        kind = 'invalid_json'
    elif type(code) not in (int, str) or code not in (0, '0'):
        kind = 'platform_rejected'
    elif not isinstance(payload.get('data'), dict):
        kind = 'invalid_data'
    else:
        return payload['data']
    safe_status = status if type(status) is int and 100 <= status <= 599 else 0
    raise ValidationError(f'GMV_MAX_OFFICIAL:{endpoint}:{kind}:http={safe_status}:code={numeric_code}', code='gmv_max_' + kind)


def run_day(*, actor, mapping_id, day, commit=False, guard_job=None, commit_receipt=None,
            expected_shop_authorization_id=None):
    def load(lock=False):
        q = TikTokAdsAdvertiserMapping.objects
        if lock:
            q = q.select_for_update()
        m = q.select_related('store__platform','integration_config','tenant').get(
            pk=mapping_id, tenant_id=actor.tenant_id)
        if (not user_has_integration_permission(actor, 'integrations.store.authorize')
                or not mapping_allowed(actor, m, 'integrations.store.authorize')):
            raise PermissionDenied('Ads mapping is outside the actor permission scope.')
        return m
    actor.refresh_from_db()
    mapping = load()
    frozen = _mapping_snapshot(mapping)
    auth = shop_authorization(mapping)
    if expected_shop_authorization_id is not None and auth.pk != expected_shop_authorization_id:
        raise ValidationError("GMV Max Shop authorization changed.")
    shop_identity = (auth.pk, auth.platform_store_id, auth.updated_at)
    today = timezone.now().astimezone(ZoneInfo(mapping.timezone)).date()
    if not isinstance(day, date) or not today - timedelta(days=30) <= day < today:
        raise ValidationError('Use one completed advertiser-local day in the last 30 days.')
    try:
        lease = pilot._claim_lease(mapping.tenant_id)
    except ModelValidationError:
        if guard_job is None:
            raise
        from .ads_sync import AdsLeaseBusy
        raise AdsLeaseBusy("Ads tenant lease is busy.") from None
    try:
        token = pilot.get_custody_backend().retrieve_access_token(mapping.token_id)
        http = pilot.PlatformHttpClient()
        def guard():
            if guard_job is not None:
                guard_job()
            actor.refresh_from_db()
            current = load()
            if _mapping_snapshot(current) != frozen:
                raise ValidationError('Ads approvals or mapping changed.')
            a = shop_authorization(current)
            if (a.pk, a.platform_store_id, a.updated_at) != shop_identity:
                raise ValidationError('Shop binding changed.')
            pilot._renew_lease(mapping.tenant_id, *lease)
        def get(path, params):
            import time
            endpoint = 'account' if path == pilot.INFO_PATH else 'report' if path == REPORT_PATH else 'relationship'
            return bounded_official_get(lambda: http.request('GET', pilot.HOST + path + '?' + urlencode(params),
                headers={'Access-Token':token}, retry=False, connect_timeout=5,
                read_timeout=15, diagnostic_platform='tiktok_ads'), guard, endpoint, time.sleep)
        accounts = get(pilot.INFO_PATH, {'advertiser_ids':json.dumps([mapping.advertiser_id])}).get('list', [])
        if (len(accounts) != 1 or str(accounts[0].get('advertiser_id')) != mapping.advertiser_id
                or accounts[0].get('currency') != mapping.currency
                or account_timezone(accounts[0]) != mapping.timezone):
            raise ValidationError('Advertiser identity/currency/timezone mismatch.')
        from .gmv_max_relationship import verify_pair
        relationship = verify_pair(get, mapping.advertiser_id, auth.platform_store_id)
        if relationship['relationship_status'] != 'current_verified':
            raise ValidationError('GMV Max store identity/exclusive advertiser is not verified.')
        pages = []
        for page in range(1, 101):
            data = get(REPORT_PATH, {'advertiser_id':mapping.advertiser_id,
                'store_ids':json.dumps([auth.platform_store_id]), 'dimensions':json.dumps(['campaign_id']),
                'metrics':json.dumps(['cost','orders','gross_revenue','roi']),
                'start_date':day.isoformat(), 'end_date':day.isoformat(), 'page':page, 'page_size':PAGE_SIZE})
            pages.append(data)
            total = (data.get('page_info') or {}).get('total_page')
            empty = (total == 0 and type(total) is int and page == 1
                     and (data.get('page_info') or {}).get('total_number') == 0
                     and data.get('list') == [])
            if not empty and (type(total) is not int or not 1 <= total <= 100):
                raise ValidationError('GMV Max page total is invalid.')
            if page >= total:
                break
        totals = summarize(pages)
        payload = {'schema':'gmv-max-day-v1', 'advertiser_id':mapping.advertiser_id,
            'platform_store_id':auth.platform_store_id, 'date':day.isoformat(),
            'currency':mapping.currency, 'timezone':mapping.timezone,
            'report_scope':'GMV_MAX_CAMPAIGN', 'store_evidence':relationship['store_evidence'],
            'exclusive_authorization':{k:v for k,v in relationship.items() if k != 'store_evidence'}, 'pages':pages}
        content_hash = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        result = {**totals,'date':day.isoformat(),'currency':mapping.currency,
            'timezone':mapping.timezone,'advertiser_id':mapping.advertiser_id,
            'platform_store_id':auth.platform_store_id,'payload_hash':content_hash,
            'committed':False,'storage':'verified_raw_snapshot','report_refreshed':False}
        if commit:
            guard()
            with transaction.atomic():
                if guard_job is not None:
                    guard_job(lock=True)
                locked_lease = TikTokAdsSyncLease.objects.select_for_update().get(tenant_id=mapping.tenant_id)
                if ((locked_lease.owner_token,locked_lease.generation) != lease
                        or locked_lease.lease_expires_at <= timezone.now()):
                    raise ValidationError('Ads lease lost before commit.')
                lock_runtime_approval()
                current = load(lock=True)
                if _mapping_snapshot(current, lock=True) != frozen:
                    raise ValidationError('Ads approval changed before commit.')
                a = shop_authorization(current,lock=True)
                if (a.pk,a.platform_store_id,a.updated_at) != shop_identity:
                    raise ValidationError('Shop identity changed before commit.')
                row, created = SharedAdvertisingRawPayload.objects.get_or_create(
                    tenant_id=mapping.tenant_id,store_id=mapping.store_id,platform='tiktok',
                    endpoint=REPORT_PATH,payload_hash=content_hash,defaults={'payload':payload})
                if row.payload != payload or summarize(row.payload['pages']) != totals:
                    raise ValidationError('GMV Max database readback differs from API evidence.')
                audit = IntegrationAuditLog.objects.create(tenant_id=mapping.tenant_id,
                    integration_config_id=mapping.integration_config_id,actor=actor,
                    action='ads_gmv_max_day',result='success',masked_detail={**result,
                        'committed':True,'raw_payload_id':row.pk,'created':created,'mapping_id':mapping.pk})
                result.update(committed=True,raw_payload_id=row.pk,created=created,audit_id=audit.pk)
                if commit_receipt is not None:
                    commit_receipt(result)
        return result
    finally:
        pilot._release_lease(mapping.tenant_id,*lease)
