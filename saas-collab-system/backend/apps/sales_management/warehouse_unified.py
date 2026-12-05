from datetime import datetime
from zoneinfo import ZoneInfo
from django.db.models import Case, IntegerField, Value, When
"""Bridge unified warehouse SyncJobs to the durable per-order state machine."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.integrations.models import SyncJob
from .warehouse_failure_guard import CircuitOpen, shared_guard
from .warehouse_order_models import OrderWarehouseLookup


def managed_country_pairs():
    """Tenant/country pairs claimed by any lookup job, enabled or not."""
    jobs = SyncJob.objects.filter(resource_type__in=["warehouse_order_lookup", "warehouse_order_history_lookup"],
                                  integration_config__environment='production',
                                  warehouse_authorization__isnull=False)
    return set((tenant_id, (country or "").upper()) for tenant_id, country in
               jobs.values_list("tenant_id", "warehouse_authorization__warehouse__country_code").distinct()
               if country)


def managed_for_order(order):
    country = getattr(order.store, 'country_code', '') or ''
    return bool(country and SyncJob.objects.filter(
        resource_type__in=['warehouse_order_lookup', 'warehouse_order_history_lookup'], tenant_id=order.tenant_id,
        integration_config__environment='production',
        warehouse_authorization__warehouse__country_code__iexact=country).exists())


def managed_for_order_id(order_id):
    pair = OrderWarehouseLookup.objects.filter(pk=order_id).values_list(
        "order__tenant_id", "order__store__country_code").first()
    return bool(pair and (pair[0], (pair[1] or "").upper()) in managed_country_pairs())


def _raise_if_all_warehouses_cooling(authorizations, *, tenant_id, now, guard_factory):
    """Stop before discovery/selection only when every active source is cooling."""
    if not authorizations:
        return
    deadlines = []
    for authorization in authorizations:
        try:
            deadline = guard_factory().cooldown_until(
                tenant_id=tenant_id, warehouse_id=authorization.warehouse_id,
                authorization_version=str(authorization.pk) + ':' + str(getattr(authorization, 'updated_at', '')),
                config_version=str(authorization.integration_config_id) + ':' + str(getattr(authorization.integration_config, 'updated_at', '')))
        except CircuitOpen as exc:
            deadline = getattr(exc, 'retry_at', None) or now + timedelta(minutes=5)
        if deadline is None or deadline <= now:
            return
        deadlines.append(deadline)
    stopped = CircuitOpen('circuit_open: all same-country warehouses are cooling')
    stopped.retry_at = min(deadlines)
    raise stopped

def process_next_lookup(job, *, run_guard=None, readiness=None, permission_cache=None,
                        cleanup_expired_polling=True, daily_slot=0):
    """Process at most one eligible requested order for this job's authorization."""
    now = timezone.now()
    if run_guard is not None and not run_guard():
        from rest_framework.exceptions import ValidationError
        raise ValidationError('WAREHOUSE_LOOKUP_STOPPED')
    auth = job.warehouse_authorization
    if (job.resource_type not in {"warehouse_order_lookup", "warehouse_order_history_lookup"} or not auth or
            auth.tenant_id != job.tenant_id or auth.warehouse.tenant_id != job.tenant_id):
        return None
    policy = (job.sync_scope or {}).get('warehouse_window') or {}
    if cleanup_expired_polling and policy:
        scan_lookup_window(job, now)
    country = (auth.warehouse.country_code or "").upper()
    if not country:
        return None
    from apps.integrations.models import WarehouseAuthorization
    active_sources = list(WarehouseAuthorization.objects.filter(
        tenant_id=job.tenant_id, status='active', warehouse__tenant_id=job.tenant_id,
        warehouse__status='active', warehouse__country_code__iexact=country
    ).select_related('integration_config').order_by('warehouse_id', 'pk'))
    _raise_if_all_warehouses_cooling(active_sources, tenant_id=job.tenant_id, now=now,
                                     guard_factory=shared_guard)
    window_start, window_end, window_allowed = lookup_window(policy, now)
    if not window_allowed:
        return None
    scoped = OrderWarehouseLookup.objects.filter(
        order__tenant_id=job.tenant_id, order__store__country_code__iexact=country,
    )
    if policy:
        scoped = scoped.filter(order__created_at_utc__gte=window_start,
            order__created_at_utc__lt=window_end, order__store_id__in=policy.get('store_ids', []))
    # Preserve older pending states; this window only limits eligibility.
    scoped = scoped.exclude(status='cancelled')
    if cleanup_expired_polling:
        scoped.exclude(status__in=['pending', 'running']).filter(next_query_at__lte=now).filter(
            Q(polling_until__isnull=True) | Q(polling_until__lte=now)
        ).update(next_query_at=None)
    eligible = scoped.filter(
        (Q(status="pending") & (Q(lease_until__isnull=True) | Q(lease_until__lte=now))) |
        Q(status="running", lease_until__lte=now) |
        (~Q(status__in=["pending", "running"]) & Q(next_query_at__lte=now) &
         Q(polling_until__gt=now))
    )
    # Bound database work and serialize competing unified dispatchers while selecting.
    with transaction.atomic():
        ordered = eligible.annotate(_query_priority=Case(
            When(status__in=['pending', 'running'], checked_at__isnull=True, then=Value(0)),
            When(status__in=['pending', 'running'], then=Value(1)),
            default=Value(2), output_field=IntegerField(),
        )).select_for_update(skip_locked=True, of=('self',)).order_by(
            "_query_priority", "requested_at", "pk")
        lookup_pk = None
        age_bucket = None
        if (job.sync_scope or {}).get('warehouse_window', {}).get('mode', 'daily') == 'daily':
            recent_edge = now - timedelta(days=3)
            layers = [('recent', Q(order__created_at_utc__gte=recent_edge)),
                      ('older', Q(order__created_at_utc__lt=recent_edge))]
            preferred, fallback = (layers[1], layers[0]) if daily_slot % 5 == 4 else (layers[0], layers[1])
            lookup_pk = ordered.filter(preferred[1]).values_list('pk', flat=True).first()
            if lookup_pk is not None:
                age_bucket = preferred[0]
            else:
                lookup_pk = ordered.filter(fallback[1]).values_list('pk', flat=True).first()
                if lookup_pk is not None:
                    age_bucket = fallback[0]
        else:
            lookup_pk = ordered.values_list("pk", flat=True).first()
        if lookup_pk is None:
            return None
        row = OrderWarehouseLookup.objects.select_related(
            "order__store", "requested_by").defer("order__source_details").get(pk=lookup_pk)
        from .warehouse_order_policy import complete_shipment, unpaid
        if row.status == 'matched' and complete_shipment((row.snapshot or {}).get('packages', [])) or unpaid(row.order):
            if row.status not in {'pending', 'running'}:
                OrderWarehouseLookup.objects.filter(pk=row.pk, revision=row.revision).update(next_query_at=None)
            elif row.status == 'pending' or row.status == 'running' and row.lease_until and row.lease_until <= now:
                OrderWarehouseLookup.objects.filter(pk=row.pk, revision=row.revision).update(status='deferred', next_query_at=None, lease=None, lease_until=None)
            return {'lookup_id': row.pk, 'status': 'deferred', 'queried': False, 'age_bucket': age_bucket}
        if row.status not in {"pending", "running"}:
            if not row.polling_until or row.polling_until <= now:
                return None
            from .warehouse_order_policy import unpaid
            if unpaid(row.order):
                OrderWarehouseLookup.objects.filter(pk=row.pk, revision=row.revision).update(next_query_at=None)
                return {'lookup_id': row.pk, 'status': 'deferred', 'queried': False, 'age_bucket': age_bucket}
            blocked = row.status == 'blocked' or any(check.get('status') == 'blocked' for check in row.checks)
            if blocked:
                from .warehouse_orders import scheduled_ready
                if not scheduled_ready(row, readiness=readiness, permission_cache=permission_cache):
                    OrderWarehouseLookup.objects.filter(pk=row.pk, revision=row.revision).update(
                        next_query_at=min(now + timedelta(hours=1), row.polling_until))
                    return {'lookup_id': row.pk, 'status': 'blocked', 'queried': False, 'age_bucket': age_bucket}
            from .warehouse_orders import request_lookup
            renewed = request_lookup(row.order_id, row.requested_by, scheduled=True)
            if not renewed or renewed.status not in {"pending", "running"}:
                return None
            row = renewed
        lookup_id, revision = row.pk, str(row.revision)

    if run_guard is not None and not run_guard():
        return {"lookup_id": lookup_id, "status": "blocked", "queried": False}
    from .warehouse_orders import synchronize
    result = synchronize(lookup_id, revision, run_guard=run_guard)
    return {"lookup_id": lookup_id, "status": result,
            "queried": result not in {"superseded", "already_running", "cancelled"}, 'age_bucket': age_bucket}


def lookup_window(policy, now):
    from rest_framework.exceptions import ValidationError
    local = now.astimezone(ZoneInfo('Asia/Shanghai'))
    mode = policy.get('mode', 'daily')
    if mode == 'daily':
        return now - timedelta(days=7), now, True
    if mode not in {'history_september_2026', 'history_november_2026'}:
        raise ValidationError('WAREHOUSE_LOOKUP_WINDOW_INVALID')
    month = 11 if mode == 'history_november_2026' else 9
    start = datetime(2026, month, 1, tzinfo=ZoneInfo('Asia/Shanghai'))
    end = datetime(2026, month + 1, 1, tzinfo=ZoneInfo('Asia/Shanghai'))
    anytime = mode == 'history_november_2026' and policy.get('execution_mode') == 'anytime'
    return start, end, anytime or local.hour >= 20 or local.hour < 6

def scan_lookup_window(job, now, limit=None):
    """Bounded durable discovery; cursor and lookup creation commit together."""
    from apps.integrations.models import SyncCursor
    from apps.commerce.models import SalesOrder
    from .warehouse_orders import request_lookup, require_access, is_platform_cancelled
    from .warehouse_order_policy import complete_shipment, unpaid
    policy = (job.sync_scope or {}).get('warehouse_window', {})
    start, end, allowed = lookup_window(policy, now)
    if not allowed:
        return
    if policy.get('mode', 'daily') == 'daily':
        return _scan_daily_discovery(job, now, limit=200 if limit is None else limit)
    if limit is None:
        limit = 50
    country = job.warehouse_authorization.warehouse.country_code
    with transaction.atomic():
        cursor, _ = SyncCursor.objects.select_for_update().get_or_create(
            tenant_id=job.tenant_id, sync_job=job, cursor_key='warehouse-discovery',
            defaults={'cursor_value': '', 'detail_state': {}})
        state = dict(cursor.detail_state or {})
        mode = policy.get('mode', 'daily')
        scope = {'mode': mode, 'country': country, 'tenant': job.tenant_id, 'store_ids': policy.get('store_ids')}
        if not isinstance(scope['store_ids'], list) or not scope['store_ids']:
            from rest_framework.exceptions import ValidationError
            raise ValidationError('WAREHOUSE_FROZEN_STORES_REQUIRED')
        if state.get('scope') not in (None, scope):
            from rest_framework.exceptions import ValidationError
            raise ValidationError('WAREHOUSE_DISCOVERY_SCOPE_CHANGED')
        last = int(state.get('last_pk', 0))
        orders = SalesOrder.objects.filter(tenant_id=job.tenant_id,
            store__country_code__iexact=country, store_id__in=scope['store_ids'], created_at_utc__gte=start,
            created_at_utc__lt=end, pk__gt=last).select_for_update(of=('self',)).select_related('authorization__created_by', 'store').order_by('pk')
        batch = list(orders[:limit])
        from django.contrib.auth import get_user_model
        from rest_framework.exceptions import PermissionDenied
        actor = get_user_model().objects.get(pk=policy.get('actor_id', 1), tenant_id=job.tenant_id, is_active=True)
        blocked = int(state.get('blocked_in_pass', 0))
        for order in batch:
            existing = OrderWarehouseLookup.objects.select_for_update().filter(order=order).first()
            terminal = existing and (existing.status == 'cancelled' or existing.status == 'matched' and complete_shipment((existing.snapshot or {}).get('packages', [])))
            if not is_platform_cancelled(order) and not terminal and not unpaid(order):
                try:
                    require_access(actor, order)
                except PermissionDenied:
                    blocked += 1
                else:
                    if existing is None:
                        request_lookup(order.pk, actor, manual=True)
                    elif (existing.status not in {'pending', 'running'} and not existing.next_query_at
                          and mode in {'history_september_2026', 'history_november_2026'}
                          and not SyncCursor.objects.filter(sync_job=job, tenant_id=job.tenant_id, cursor_key=f'warehouse-recovered:{order.pk}').exists()):
                        # Retain revision/retry state. A due scheduled request uses
                        # the shared lookup lock; no direct broker fan-out.
                        SyncCursor.objects.create(sync_job=job,tenant_id=job.tenant_id,cursor_key=f'warehouse-recovered:{order.pk}',cursor_value='once')
                        existing.next_query_at = now
                        existing.polling_until = now + timedelta(days=7)
                        existing.requested_by = actor
                        existing.save(update_fields=['next_query_at', 'polling_until', 'requested_by'])
            last = order.pk
        exhausted = len(batch) < limit
        # Repeat discovery passes: newly imported old-dated orders and permission
        # changes are revisited; existing per-order state prevents duplicate queries.
        cursor.detail_state = {'scope': scope, 'last_pk': 0 if exhausted else last,
            'scan_exhausted': exhausted, 'blocked_in_pass': 0 if exhausted else blocked,
            'last_pass_blocked': blocked if exhausted else state.get('last_pass_blocked', 0),
            'last_scanned_at': now.isoformat()}
        cursor.save(update_fields=['detail_state', 'updated_at'])

def _scan_daily_discovery(job, now, limit=200):
    """Incrementally discover only missing lookups, with bounded age-layer budgets."""
    from apps.integrations.models import SyncCursor
    from apps.commerce.models import SalesOrder
    from django.db.models import Exists, OuterRef
    from .warehouse_orders import request_lookup, require_access, is_platform_cancelled
    from .warehouse_order_policy import complete_shipment, unpaid
    from django.contrib.auth import get_user_model
    from rest_framework.exceptions import PermissionDenied
    policy = (job.sync_scope or {}).get('warehouse_window', {})
    start, end, allowed = lookup_window(policy, now)
    if not allowed:
        return
    country = job.warehouse_authorization.warehouse.country_code
    stores = policy.get('store_ids')
    if not isinstance(stores, list) or not stores:
        from rest_framework.exceptions import ValidationError
        raise ValidationError('WAREHOUSE_FROZEN_STORES_REQUIRED')
    actor = get_user_model().objects.get(pk=policy.get('actor_id', 1), tenant_id=job.tenant_id, is_active=True)
    cutoff = now - timedelta(days=3)
    with transaction.atomic():
        cursor, _ = SyncCursor.objects.select_for_update().get_or_create(
            tenant_id=job.tenant_id, sync_job=job, cursor_key='warehouse-discovery',
            defaults={'cursor_value': '', 'detail_state': {}})
        state = dict(cursor.detail_state or {})
        scope = {'mode': 'daily', 'country': country, 'tenant': job.tenant_id, 'store_ids': stores}
        if state.get('scope') not in (None, scope):
            from rest_framework.exceptions import ValidationError
            raise ValidationError('WAREHOUSE_DISCOVERY_SCOPE_CHANGED')
        layers = dict(state.get('daily_layers') or {})
        absent = OrderWarehouseLookup.objects.filter(order_id=OuterRef('pk'))
        aggregate_blocked = 0
        recent_cap = min(160, (limit * 4 + 4) // 5)
        older_cap = min(40, limit - recent_cap)
        for layer, lo, hi, cap in (('recent', cutoff, end, recent_cap), ('older', start, cutoff, older_cap)):
            if cap <= 0:
                continue
            layer_state = dict(layers.get(layer) or {})
            last = int(layer_state.get('last_pk', 0))
            qs = SalesOrder.objects.filter(tenant_id=job.tenant_id, store__country_code__iexact=country,
                store_id__in=stores, created_at_utc__gte=lo, created_at_utc__lt=hi
            ).annotate(_has_lookup=Exists(absent)).filter(_has_lookup=False).select_for_update(of=('self',)).select_related(
                'authorization__created_by', 'store').defer('source_details').order_by('pk')
            batch = list(qs.filter(pk__gt=last)[:cap])
            if last and len(batch) < cap:
                # A moving date window can admit lower-PK orders after the last pass.
                # Spend the remaining budget on wraparound now, rather than losing
                # a near-expiry order before the next scheduled cycle.
                batch += list(qs.filter(pk__lte=last)[:cap - len(batch)])
            blocked = int(layer_state.get('blocked_in_pass', 0))
            for order in batch:
                if not is_platform_cancelled(order) and not unpaid(order):
                    try:
                        require_access(actor, order)
                    except PermissionDenied:
                        blocked += 1
                    else:
                        # Recheck inside the transaction; successful creation and cursor progress commit together.
                        if not OrderWarehouseLookup.objects.select_for_update().filter(order=order).exists():
                            if not request_lookup(order.pk, actor, manual=True):
                                raise RuntimeError('warehouse daily discovery request failed; cursor transaction rolled back')
                last = order.pk
            exhausted = len(batch) < cap
            layers[layer] = {'last_pk': 0 if exhausted else last, 'scan_exhausted': exhausted,
                'blocked_in_pass': 0 if exhausted else blocked,
                'last_pass_blocked': blocked if exhausted else layer_state.get('last_pass_blocked', 0)}
            aggregate_blocked += layers[layer]['blocked_in_pass']
        cursor.detail_state = {'scope': scope, 'daily_layers': layers,
            'scan_exhausted': all(layers.get(k, {}).get('scan_exhausted', False) for k in ('recent', 'older')),
            'last_pass_blocked': sum(v.get('last_pass_blocked', 0) for v in layers.values()),
            'blocked_in_pass': aggregate_blocked, 'last_scanned_at': now.isoformat()}
        cursor.save(update_fields=['detail_state', 'updated_at'])
