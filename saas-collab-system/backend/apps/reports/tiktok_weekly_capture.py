"""Opt-in low-concurrency capture: report data only, no changes to existing jobs."""
import json
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from time import sleep
from zoneinfo import ZoneInfo

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.influencers.tiktok_product_sync import run_window
from apps.integrations.models import TikTokAdsAdvertiserMapping, TikTokAdsSyncLease
from apps.masterdata.models import StoreMaster

from .models import TikTokAdvertisingDaySnapshot, TikTokWeeklyCaptureRun
from .tiktok_advertising_daily import run_day as advertising_day
from .tiktok_commission_daily import run_day as commission_day

DAY_QUEUE = 'tiktok-weekly-capture'
PLAN_KEYS = ('store_ids', 'mapping_ids')
RUN_LIMIT = 2 * 60 * 60


def parse_plan(raw):
    if not isinstance(raw, str) or len(raw) > 16384:
        raise ValueError('Invalid TikTok weekly capture plan size.')
    plan = json.loads(raw)
    if not isinstance(plan, dict) or set(plan) != {'tenant_id', 'actor_id', *PLAN_KEYS}:
        raise ValueError('Invalid TikTok weekly capture plan fields.')
    for key in ('tenant_id', 'actor_id'):
        if type(plan[key]) is not int or plan[key] < 1:
            raise ValueError('Invalid TikTok weekly capture actor or tenant.')
    for key in PLAN_KEYS:
        ids = plan[key]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 80
                or any(type(pk) is not int or pk < 1 for pk in ids) or len(set(ids)) != len(ids)):
            raise ValueError('Invalid TikTok weekly capture store or mapping selection.')
    return plan


def _subjects(plan):
    tenant = plan['tenant_id']
    stores = list(StoreMaster.objects.filter(tenant_id=tenant, platform__platform_type='tiktok',
                                            status='active', pk__in=plan['store_ids']).order_by('pk'))
    mappings = list(TikTokAdsAdvertiserMapping.objects.filter(
        tenant_id=tenant, store_id__in=plan['store_ids'], enabled=True, pk__in=plan['mapping_ids'],
    ).order_by('pk'))
    if len(stores) != len(plan['store_ids']) or len(mappings) != len(plan['mapping_ids']):
        raise ValueError('TikTok weekly scope no longer matches active authorized sources.')
    return stores, mappings


def _safe_failure(exc):
    # Provider exceptions can carry credentials or request bodies. Store only known diagnostic classes.
    if isinstance(exc, ValidationError):
        codes = exc.get_codes()
        if codes == ['gmv_max_report_page_limit']:
            return 'advertising_report_page_limit'
        if codes == ['gmv_max_request_limit']:
            return 'request_budget_exceeded'
    text = str(exc).lower()
    if type(exc).__name__ == 'SoftTimeLimitExceeded':
        return 'time_budget_exceeded'
    for needle, reason in (
        ('rate_limited', 'rate_limited'), ('http=429', 'rate_limited'), ('36009002', 'rate_limited'),
        ('lease', 'other_collection_active'),
        ('collection is active', 'other_collection_active'), ('budget', 'request_budget_exceeded'),
        ('reconcile', 'advertising_totals_mismatch'), ('pagination', 'pagination_incomplete'),
        ('authorized', 'authorization_failure'), ('permission', 'authorization_failure'),
        ('not_available', 'source_day_not_ready'), ('binding', 'source_binding_changed'),
    ):
        if needle in text:
            return reason
    return 'collection_failed'


def _has_complete_ad_snapshot(tenant_id, mapping_id, day):
    return TikTokAdvertisingDaySnapshot.objects.filter(
        mapping_id=mapping_id, business_date=day, mapping__tenant_id=tenant_id, store__tenant_id=tenant_id,
        store_id=F('mapping__store_id'), advertiser_id=F('mapping__advertiser_id'),
        currency=F('mapping__currency'), timezone=F('mapping__timezone'),
        metrics__schema='tiktok-advertising-details-day-v1', metrics__status='spend_reconciled',
    ).exclude(report_totals={}).exists()


def _ads_collection_busy(tenant_id):
    return TikTokAdsSyncLease.objects.filter(
        tenant_id=tenant_id, lease_expires_at__gt=timezone.now(),
    ).exists()


@contextmanager
def _capture_claim_lock(tenant_id):
    if connection.vendor != 'mysql':
        yield True
        return
    name_digest = sha256(f"{connection.settings_dict['NAME']}:{tenant_id}".encode()).hexdigest()[:24]
    name = f'tk-weekly-capture:{name_digest}'
    with connection.cursor() as cursor:
        cursor.execute('SELECT GET_LOCK(%s, 2)', [name])
        acquired = cursor.fetchone() == (1,)
    if not acquired:
        yield False
        return
    try:
        yield True
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SELECT RELEASE_LOCK(%s)', [name])


def _reserve_capture(tenant_id, schedule_date, now):
    # The receipt claim must not acquire an exclusive lock on the shared Tenant row.
    with _capture_claim_lock(tenant_id) as acquired:
        if not acquired:
            return None, 'capture_claim_busy'
        for attempt in range(2):
            try:
                with transaction.atomic():
                    existing = TikTokWeeklyCaptureRun.objects.filter(tenant_id=tenant_id)
                    if existing.filter(schedule_date=schedule_date).exists():
                        return None, 'already_attempted'
                    if existing.filter(status='running', started_at__gt=now - timedelta(seconds=RUN_LIMIT + 300)).exists():
                        return None, 'previous_capture_active'
                    receipt, created = existing.get_or_create(
                        schedule_date=schedule_date, defaults={'tenant_id': tenant_id, 'started_at': now},
                    )
                    return (receipt, None) if created else (None, 'already_attempted')
            except OperationalError as exc:
                if not exc.args or exc.args[0] not in (1205, 1213):
                    raise
                if attempt:
                    return None, 'capture_database_busy'
                sleep(2)


def execute_capture(plan, *, now=None):
    if not settings.TIKTOK_WEEKLY_CAPTURE_ENABLED:
        return {'status': 'disabled'}
    now = now or timezone.now()
    schedule_date = now.astimezone(ZoneInfo('Asia/Shanghai')).date()
    stores, mappings = _subjects(plan)
    actor = get_user_model().objects.get(tenant_id=plan['tenant_id'], pk=plan['actor_id'], is_active=True)
    run, claim_status = _reserve_capture(plan['tenant_id'], schedule_date, now)
    if claim_status:
        return {'status': claim_status, 'schedule_date': str(schedule_date)}
    units = []
    actions = [('products', s.pk, s.timezone) for s in stores]
    actions += [('commission', s.pk, s.timezone) for s in stores]
    actions += [('advertising', m.pk, m.timezone) for m in mappings]
    terminal = 'success'
    deferred = {}

    def record_unit(index, receipt, day, *, may_defer):
        nonlocal terminal
        kind, pk = receipt['kind'], receipt['subject_id']
        try:
            if kind == 'advertising':
                if _has_complete_ad_snapshot(plan['tenant_id'], pk, day):
                    units[index] = {**receipt, 'status': 'already_verified'}
                    return
                if _ads_collection_busy(plan['tenant_id']):
                    if may_defer:
                        deferred[index] = (receipt, day)
                        units[index] = {**receipt, 'status': 'running', 'reason': 'other_collection_active'}
                    else:
                        units[index] = {**receipt, 'status': 'failed', 'reason': 'other_collection_active'}
                        terminal = 'partial'
                    return
            if kind == 'products':
                value = run_window(actor, pk, day, day + timedelta(days=1), apply=True,
                                   request_interval=2, page_budget=10, preserve_previous=True)
            elif kind == 'commission':
                value = commission_day(actor=actor, store_id=pk, day=day, apply=True, max_pages=20)
            else:
                value = advertising_day(actor=actor, mapping_id=pk, day=day, apply=True, max_requests=80)
            state = value.get('storage_status', value.get('status'))
            partial = value.get('amount_complete') is False or value.get('status') == 'spend_reconciled_with_gap'
            units[index] = {**receipt, 'status': 'partial' if partial else state}
            if partial:
                terminal = 'partial'
        except Exception as exc:
            reason = _safe_failure(exc)
            units[index] = {**receipt, 'status': 'failed', 'reason': reason}
            terminal = 'stopped' if reason in ('rate_limited', 'time_budget_exceeded') else 'partial'

    def publish_units():
        TikTokWeeklyCaptureRun.objects.filter(pk=run.pk).update(units=units)

    try:
        for offset in (1, 2):
            for kind, pk, zone in actions:
                if not settings.TIKTOK_WEEKLY_CAPTURE_ENABLED:
                    terminal = 'stopped'
                    break
                # GMV Max reporting can lag up to 24 hours after the advertiser-local day ends.
                day_offset = offset + int(kind == 'advertising')
                day = now.astimezone(ZoneInfo(zone)).date() - timedelta(days=day_offset)
                receipt = {'kind': kind, 'subject_id': pk, 'date': str(day)}
                units.append({**receipt, 'status': 'running'})
                publish_units()
                record_unit(len(units) - 1, receipt, day, may_defer=True)
                if terminal == 'stopped':
                    break
                publish_units()
                sleep(2)
            if terminal == 'stopped':
                break
        # Revisit only units that never called the provider, once, after other work.
        for index in tuple(deferred):
            if terminal == 'stopped':
                break
            if not settings.TIKTOK_WEEKLY_CAPTURE_ENABLED:
                terminal = 'stopped'
                break
            receipt, day = deferred.pop(index)
            units[index] = {**receipt, 'status': 'running'}
            publish_units()
            record_unit(index, receipt, day, may_defer=False)
            publish_units()
            if terminal != 'stopped':
                sleep(2)
    except BaseException:
        terminal = 'failed'
        raise
    finally:
        for index, (receipt, _) in deferred.items():
            units[index] = {**receipt, 'status': 'failed', 'reason': 'other_collection_active'}
        TikTokWeeklyCaptureRun.objects.filter(pk=run.pk).update(
            units=units, status=terminal, finished_at=timezone.now(),
        )
    return {'status': terminal, 'run_id': run.pk, 'unit_count': len(units)}


@shared_task(name='apps.reports.tiktok_weekly_capture.run_capture',
             queue=DAY_QUEUE, soft_time_limit=RUN_LIMIT - 60, time_limit=RUN_LIMIT, ignore_result=True)
def run_capture():
    if not settings.TIKTOK_WEEKLY_CAPTURE_ENABLED:
        return {'status': 'disabled'}
    return execute_capture(parse_plan(settings.TIKTOK_WEEKLY_CAPTURE_PLAN))
