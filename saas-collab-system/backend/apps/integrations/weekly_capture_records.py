"""Scoped, read-only display of real TikTok weekly capture receipts."""
from collections import deque
from datetime import datetime, time, timedelta, timezone

from django.utils import timezone as django_timezone

from apps.permissions.ui_p6_scopes import filter_store_authorizations, integration_values_allowed
from apps.permissions.services import get_permission_data_scopes
from apps.reports.models import TikTokWeeklyCaptureRun

from .ads_subject import mapping_allowed
from .models import MarketplaceStoreAuthorization, TikTokAdsAdvertiserMapping

RESOURCE = 'tiktok_weekly_capture'
KINDS = {'products': 'platform_product', 'commission': 'affiliate_order', 'advertising': 'advertising_report'}
STATES = {'completed': 'success', 'saved': 'success', 'unchanged': 'success', 'running': 'running',
          'partial': 'partial', 'failed': 'failed', 'already_verified': 'skipped', 'retained_previous': 'skipped'}
REASONS = {
    'rate_limited', 'time_budget_exceeded', 'other_collection_active', 'request_budget_exceeded',
    'advertising_report_page_limit', 'advertising_totals_mismatch', 'pagination_incomplete', 'authorization_failure',
    'source_day_not_ready', 'source_binding_changed', 'collection_failed',
}


def _stores(user):
    auths = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=user.tenant_id, platform='tiktok', store__tenant_id=user.tenant_id,
    )
    for permission in ('integrations.view', 'integrations.store.view'):
        auths = filter_store_authorizations(user, auths, permission)
    return {auth.store_id: auth.store for auth in auths.select_related('store').only(
        'store_id', 'store__code', 'store__name', 'store__country_code',
    )}


def weekly_capture_records(user, params):
    stores = _stores(user)
    scope_cache = {}

    def scopes(actor, permission, *, resource_code=None, cache=None):
        return get_permission_data_scopes(actor, permission, resource_code=resource_code, cache=scope_cache)

    visible_kinds = {
        kind: {pk for pk, store in stores.items() if integration_values_allowed(
            user, 'integrations.view', platform='tiktok', environment='production',
            regions=[store.country_code or '__UNKNOWN__'], resource_type=resource, store_id=pk, scope_resolver=scopes,
        )}
        for kind, resource in KINDS.items() if kind != 'advertising'
    }
    mappings = {
        mapping.pk: mapping for mapping in TikTokAdsAdvertiserMapping.objects.filter(
            tenant_id=user.tenant_id, store_id__in=stores, integration_config__tenant_id=user.tenant_id,
        ).select_related('integration_config', 'store') if mapping_allowed(
            user, mapping, 'integrations.view', scope_resolver=scopes,
        )
    }
    size = min(100, max(1, int(params.get('page_size', 50))))
    page = max(1, int(params.get('page', 1)))
    cutoff = django_timezone.now() - timedelta(days=90)
    runs = TikTokWeeklyCaptureRun.objects.filter(
        tenant_id=user.tenant_id, schedule_date__gte=cutoff.date(), started_at__gte=cutoff,
    ).order_by('-started_at', '-pk')
    if (params.get('platform') not in (None, '', 'tiktok')
            or params.get('resource_type') not in (None, '', RESOURCE)
            or params.get('trigger_type') not in (None, '', 'scheduled')
            or params.get('sync_job_id') or params.get('run_pk') or not stores):
        runs = runs.none()
    for key, lookup, offset in [('started_from', 'gte', 0), ('started_to', 'lt', 1)]:
        if params.get(key):
            day = datetime.strptime(params[key], '%Y-%m-%d').date() + timedelta(days=offset)
            runs = runs.filter(**{f'started_at__{lookup}': datetime.combine(day, time.min, timezone.utc)})
    items = []
    tail = deque(maxlen=size)
    total = 0
    for run in runs.iterator(chunk_size=8):
        batch_id = f'tk-weekly-{run.pk}'
        for pos, unit in enumerate(run.units, 1):
            kind, subject_id = unit.get('kind'), unit.get('subject_id')
            mapping = mappings.get(subject_id) if kind == 'advertising' else None
            if kind == 'advertising':
                # A mapping edited after the run cannot prove historical store ownership.
                if not mapping or mapping.updated_at > run.started_at:
                    continue
                store_id = mapping.store_id
            elif kind in visible_kinds and subject_id in visible_kinds[kind]:
                store_id = subject_id
            else:
                continue
            if params.get('subject_key') not in (None, '', f'store:{store_id}'):
                continue
            if params.get('store_id') not in (None, '', str(store_id)):
                continue
            status = STATES.get(unit.get('status'), 'unknown')
            if status == 'running' and run.status != 'running':
                status = 'unknown'
            if params.get('status') not in (None, '', status):
                continue
            row_id = f'{batch_id}-{pos}'
            if params.get('run_id') not in (None, '', batch_id, row_id, str(run.pk)):
                continue
            store = stores[store_id]
            reason = unit.get('reason')
            row = dict(id=row_id, run_id=batch_id, record_source='tiktok_weekly',
                       resource_type=RESOURCE, platform='tiktok', trigger_type='scheduled',
                       subject_key=f'store:{store_id}', subject_name=f'{store.code} {store.name}',
                       status=status, batch_started_at=run.started_at, batch_finished_at=run.finished_at,
                       kind=kind, business_date=unit.get('date'),
                       error_code=reason if reason in REASONS else ('collection_failed' if status == 'failed' else ''))
            if (page - 1) * size <= total < page * size:
                items.append(row)
            tail.append(row)
            total += 1
    pages = max(1, (total + size - 1) // size)
    if page > pages:
        page, items = pages, list(tail)[-(total % size or size):]
    visible_ids = set().union(*visible_kinds.values(), (mapping.store_id for mapping in mappings.values()))
    return {'results': items,
            'pagination': {'page': page, 'page_size': size, 'total': total, 'page_count': pages},
            'options': {'platforms': ['tiktok'], 'resource_types': [RESOURCE],
                        'statuses': ['running', 'success', 'partial', 'failed', 'skipped', 'unknown'],
                        'subjects': [{'value': f'store:{pk}', 'label': f'{stores[pk].code} {stores[pk].name}'}
                                     for pk in sorted(visible_ids)]}}
