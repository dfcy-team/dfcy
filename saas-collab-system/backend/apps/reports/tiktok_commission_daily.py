"""Single-day commission input for the TikTok weekly report, never an order write."""
from copy import deepcopy
from time import sleep

from django.db import OperationalError, transaction
from django.utils import timezone

from apps.influencers.management.commands.export_tiktok_shop_dataset import resolve_export_scope
from apps.influencers.tiktok_dataset_import import _scope_matches_store
from apps.influencers.tiktok_fixed_commission_trial import fetch_fixed_commission
from apps.influencers.tiktok_shop_dataset import (
    AFFILIATE_CONTRACT_VERSION, AFFILIATE_COUNT_UNIT, DatasetError, canonical_bytes, digest_bytes,
)
from apps.influencers.tiktok_video_sync import fingerprint, lock_sources
from apps.permissions.services import check_user_permission

from .models import TikTokCommissionDaySnapshot
from .tiktok_historical_reference import COMMISSION_METRICS

COUNT_KEYS = ('expected_count', 'observed_count', 'sku_row_count', 'unique_sku_count')
RETRYABLE_WRITE_ERRORS = {1205, 1213}


def _project(result, auth, day):
    coverage = result['coverage']
    if not isinstance(coverage, dict):
        raise DatasetError('commission_daily_coverage_unverified')
    expected = coverage.get('expected_count')
    if (result['store_id'] != auth.store_id or result['start_date'] != str(day)
            or result['end_date'] != str(day)
            or coverage.get('version') != AFFILIATE_CONTRACT_VERSION
            or coverage.get('count_unit') != AFFILIATE_COUNT_UNIT
            or coverage.get('status') != 'complete' or coverage.get('pagination_exhausted') is not True
            or type(expected) is not int or expected < 0
            or any(type(coverage.get(key)) is not int or coverage[key] != expected for key in COUNT_KEYS)):
        raise DatasetError('commission_daily_coverage_unverified')

    rows = {}
    missing = 0
    for source, metric, amount_key in (
        ('product_commission_rows', 'product_commission', 'product_commission'),
        ('rows', 'est_fixed_fee', 'amount'),
    ):
        seen = set()
        total_skus = 0
        for row in result[source]:
            product = row['product_id']
            if (row['date'] != str(day) or row['currency'] != auth.store.currency
                    or product in seen or not product.isascii() or not product.isdecimal()):
                raise DatasetError('commission_daily_row_scope_mismatch')
            if source == 'rows' and product not in rows:
                raise DatasetError('commission_daily_missing_product')
            seen.add(product)
            total_skus += row['sku_rows']
            rows.setdefault(product, {})[metric] = row[amount_key]
            rows[product][metric + '_missing_rows'] = row['missing_amount_rows']
            rows[product][metric + '_sku_rows'] = row['sku_rows']
            if source == 'rows':
                rows[product]['est_fixed_fee_missing_partner_rows'] = row['missing_partner_rows']
            missing += row['missing_amount_rows']
        if (source == 'product_commission_rows' and total_skus != expected) or total_skus > expected:
            raise DatasetError('commission_daily_projection_count_mismatch')

    # Full pagination with no fixed-model orders for a product proves zero fixed fees.
    for row in rows.values():
        row.setdefault('est_fixed_fee', '0')
    payload = {'schema': 'tiktok-commission-day-v1', 'sku_rows': expected, 'products': rows}
    return payload, missing == 0


def run_day(*, actor, store_id, day, apply=False, max_pages=10, verify_reference=None):
    def resolve():
        actor.refresh_from_db()
        auths, _ = resolve_export_scope(actor, [store_id], 0)
        candidate = auths[0]
        if candidate.store.status != 'active':
            raise DatasetError('commission_daily_store_disabled')
        if apply and (not check_user_permission(actor, 'influencers.manage')
                      or not _scope_matches_store(actor, candidate.store)):
            raise DatasetError('commission_daily_storage_permission_required')
        return candidate

    auth = resolve()
    frozen = fingerprint(auth)
    observed = timezone.now()

    def guard():
        if fingerprint(resolve()) != frozen:
            raise DatasetError('commission_daily_binding_changed')

    capture = fetch_fixed_commission(auth, day, day, guard=guard, max_pages=max_pages, verify_counts=True)
    payload, complete = _project(capture, auth, day)
    if verify_reference is not None:
        approved = verify_reference(deepcopy(payload), complete, auth.store.currency)
        if approved is not None:
            if not isinstance(approved, (set, frozenset)) or not approved or not approved <= COMMISSION_METRICS:
                raise DatasetError('commission_daily_reference_metric_scope_invalid')
            payload['reference_confirmed_metrics'] = sorted(approved)
            complete = complete and approved == COMMISSION_METRICS
    result = {'store_id': store_id, 'date': str(day), 'pages': capture['pages'],
              'product_count': len(payload['products']), 'amount_complete': complete}
    if 'reference_confirmed_metrics' in payload:
        result['reference_confirmed_metrics'] = payload['reference_confirmed_metrics']
    if not apply:
        return dict(result, status='dry_run')

    digest = digest_bytes(canonical_bytes(payload))
    def persist():
        lock_sources(auth)
        guard()
        existing = TikTokCommissionDaySnapshot.objects.filter(store_id=store_id, business_date=day).first()
        if existing is not None:
            if existing.observed_at > observed or (existing.amount_complete and not complete):
                return dict(result, status='retained_previous')
            old_metrics = set(existing.metrics.get('reference_confirmed_metrics', ()))
            new_metrics = set(payload.get('reference_confirmed_metrics', ()))
            if not complete and not old_metrics <= new_metrics:
                return dict(result, status='retained_previous')
            if existing.payload_hash == digest and existing.currency == auth.store.currency and existing.timezone == auth.store.timezone:
                # Advance the observation fence even when values are identical.
                existing.observed_at = observed
                existing.save(update_fields=['observed_at'])
                return dict(result, status='unchanged')
        TikTokCommissionDaySnapshot.objects.update_or_create(store_id=store_id, business_date=day, defaults={
            'timezone': auth.store.timezone, 'currency': auth.store.currency, 'observed_at': observed,
            'amount_complete': complete, 'metrics': payload, 'payload_hash': digest,
        })
        return dict(result, status='saved')

    attempts = 1 if transaction.get_connection().in_atomic_block else 2
    for attempt in range(attempts):
        try:
            with transaction.atomic():
                return persist()
        except OperationalError as exc:
            if attempt + 1 == attempts or not exc.args or exc.args[0] not in RETRYABLE_WRITE_ERRORS:
                raise
            # Retry only the rolled-back write; reuse the verified provider response.
            sleep(2)
