"""Persist a verified GMV Max advertiser day without touching existing ad facts."""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from time import sleep

from django.db import OperationalError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.influencers.tiktok_shop_dataset import canonical_bytes, digest_bytes
from apps.integrations.gmv_max_daily_detail import collect_advertiser_day

from .models import TikTokAdvertisingDaySnapshot

MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
RETRYABLE_WRITE_ERRORS = {1205, 1213}


def report_totals(capture):
    products = defaultdict(Decimal)
    for item in capture['creative']:
        products[item['item_group_id']] += Decimal(item['cost'])
    return {'campaign_cost': capture['cost'], 'unallocated_cost': capture['unallocated_cost'],
            'live_cost': str(sum((Decimal(r['cost']) for r in capture['live']), Decimal(0))),
            'product_costs': {key: str(value) for key, value in sorted(products.items())}}


def run_day(*, actor, mapping_id, day, apply=False, max_requests=30, verify_reference=None):
    observed = timezone.now()

    def summarize(capture):
        return {key: capture[key] for key in ('mapping_id', 'store_id', 'date', 'currency', 'campaign_count',
                                               'cost', 'detail_cost', 'unallocated_cost', 'status')} | {
            'creative_rows': len(capture['creative']), 'live_rows': len(capture['live']),
        }

    def persist(capture, guard):
        if verify_reference is not None:
            verify_reference(deepcopy(capture))
        summary = summarize(capture)
        payload = {'schema': 'tiktok-advertising-details-day-v1', **capture}
        encoded = canonical_bytes(payload)
        if len(encoded) > MAX_SNAPSHOT_BYTES:
            raise ValidationError('GMV Max advertiser day exceeds the storage budget.')
        digest = digest_bytes(encoded)
        scope = {key: capture[key] for key in ('store_id', 'external_shop_id', 'advertiser_id', 'currency', 'timezone')}
        attempts = 1 if transaction.get_connection().in_atomic_block else 2
        for attempt in range(attempts):
            try:
                with transaction.atomic():
                    # Recheck the binding and runtime approval on every write attempt, without re-fetching.
                    guard(lock=True)
                    key = {'mapping_id': mapping_id, 'business_date': day}
                    existing = TikTokAdvertisingDaySnapshot.objects.filter(**key).first()
                    if existing is not None:
                        if any(getattr(existing, field) != val for field, val in scope.items()):
                            raise ValidationError('GMV Max advertiser day has a different historical identity.')
                        if existing.observed_at > observed:
                            return {**summary, 'storage_status': 'retained_previous'}
                        if existing.payload_hash == digest and existing.report_totals:
                            existing.observed_at = observed
                            existing.save(update_fields=['observed_at'])
                            return {**summary, 'storage_status': 'unchanged'}
                    TikTokAdvertisingDaySnapshot.objects.update_or_create(**key, defaults={
                        **scope, 'metrics': payload, 'payload_hash': digest, 'observed_at': observed,
                        'report_totals': report_totals(capture),
                    })
                return {**summary, 'storage_status': 'saved'}
            except OperationalError as exc:
                if attempt + 1 == attempts or not exc.args or exc.args[0] not in RETRYABLE_WRITE_ERRORS:
                    raise
                sleep(2)

    result = collect_advertiser_day(actor=actor, mapping_id=mapping_id, day=day, max_requests=max_requests,
                                    commit=persist if apply else None)
    if not apply and verify_reference is not None:
        verify_reference(deepcopy(result))
    return result if apply else {**summarize(result), 'storage_status': 'dry_run'}
