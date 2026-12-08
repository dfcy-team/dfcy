"""Allowlisted persisted decision projections under the real inventory actor."""
from decimal import Decimal, InvalidOperation
from django.db.models import F
from django.utils import timezone
from .inventory_dashboard_access import resolve_inventory_access, visible_inventory_snapshots
from .inventory_dashboard_business_counts import classify_decisions, covered_counts

FLAGS = ('forecast_stockout', 'key_variant_shortage', 'supply_risk', 'excess_stock', 'new_product')


def _full_country_key(tenant_id, country_id, strategy_id, strategy_version):
    # Exact canonical identity from daily_replenishment.daily_key's full-data
    # branch. No actor impersonation or fabricated action grants are involved.
    from apps.supply_chain.services import request_hash
    from types import SimpleNamespace
    from apps.commerce.country_decisions import inventory_source_scope_signature
    from apps.supply_chain.daily_replenishment import full_country_identity
    source_scope = inventory_source_scope_signature(SimpleNamespace(tenant_id=tenant_id), country_id)
    return request_hash(full_country_identity(tenant_id, country_id, strategy_id,
        strategy_version, source_scope))


def _latest_daily(actor, country, now):
    from apps.supply_chain.models import ReplenishmentCalculationJob
    candidates = ReplenishmentCalculationJob.objects.filter(tenant_id=actor.tenant_id,
        country=country, strategy__tenant_id=actor.tenant_id, strategy__country=country,
        status='completed', processed=F('total'), expires_at__gt=now,
        strategy__active=True, strategy_version=F('strategy__version')).order_by('-business_date', '-created_at')
    for job in candidates.iterator(chunk_size=20):
        config = job.config if isinstance(job.config, dict) else {}
        daily = config.get('daily') or {}
        params = config.get('parameters') or {}
        if not isinstance(daily, dict) or not daily.get('key') or not daily.get('day'):
            continue
        if daily['key'] != _full_country_key(actor.tenant_id, country.pk, job.strategy_id, job.strategy_version):
            continue
        if not isinstance(params, dict) or params.get('analysis_mode', 'country') != 'country':
            continue
        if job.rows.count() == job.total:
            return job
    return None


def _warning_rows(rows):
    grouped = {}
    summary = {'total': 0, **{flag: 0 for flag in FLAGS}}
    for row in rows:
        key = ('spu', row.spu_id) if row.spu_id else ('sku', row.sku_id)
        payload = row.payload if isinstance(row.payload, dict) else {}
        warning = payload.get('warning') or {}
        if not isinstance(warning, dict): warning = {}
        item = grouped.setdefault(key, {'spu_id': row.spu_id,
            'spu_code': row.spu.spu_code if row.spu_id else None,
            'product_name': row.spu.product_name if row.spu_id else row.sku.product_name,
            'first_shortage_date': None, 'maximum_shortage_quantity': Decimal(0),
            'warnings': [], '_flags': set()})
        first = warning.get('first_shortage_date')
        if isinstance(first, str) and first:
            item['first_shortage_date'] = min(filter(None, [item['first_shortage_date'], first]))
        try:
            amount = Decimal(str(warning.get('maximum_shortage_quantity') or 0))
            if amount.is_finite() and amount >= 0: item['maximum_shortage_quantity'] += amount
        except (ValueError, InvalidOperation): pass
        for flag in FLAGS:
            if getattr(row, flag): item['_flags'].add(flag)
    for item in grouped.values():
        flags = item.pop('_flags')
        item['warnings'] = [flag for flag in FLAGS if flag in flags]
        item['maximum_shortage_quantity'] = str(item['maximum_shortage_quantity'])
        for flag in item['warnings']: summary[flag] += 1
    summary['total'] = len(grouped)
    return list(grouped.values())[:20], summary


def country_cards(actor, params):
    from apps.masterdata.models import CountrySiteMaster
    from apps.alerts.models import InventoryWarningRun, InventoryWarningRow
    actor, _ = resolve_inventory_access(actor)
    from apps.permissions.models import DataScope
    from apps.permissions.services import get_permission_data_scopes
    country_wide = actor.is_superuser or any(s['scope_type'] == DataScope.ScopeType.ALL for s in
        get_permission_data_scopes(actor, 'sales_management.view', resource_code='commerce.inventory'))
    snapshots = visible_inventory_snapshots(actor)
    if params.get('warehouse_id'): snapshots = snapshots.filter(warehouse_id=params['warehouse_id'])
    if params.get('warehouse_ids'):
        ids = params.getlist('warehouse_ids') if hasattr(params, 'getlist') else params['warehouse_ids']
        snapshots = snapshots.filter(warehouse_id__in=ids)
    if params.get('category_id'):
        snapshots = snapshots.filter(internal_sku__spu__category_node_id=params['category_id'])
    if str(params.get('include_virtual', 'false')).lower() != 'true':
        snapshots = snapshots.exclude(internal_sku__inventory_type='virtual')
    site = params.get('site_code') or params.get('country')
    if site: snapshots = snapshots.filter(site_code__iexact=site)
    visible = {}
    for code, sku in snapshots.order_by().values_list('site_code', 'internal_sku_id').distinct():
        if code and sku is not None: visible.setdefault(code.upper(), set()).add(sku)
    countries = CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id,
        country_code__in=visible).order_by('country_code')
    alerts, replenishment = [], []
    now = timezone.now()
    for country in countries:
        sku_ids = visible[country.country_code.upper()]
        expected = len(sku_ids)
        base = dict(country_id=country.pk, country_code=country.country_code, country_name=country.name,
            scope='country' if country_wide else 'persisted_sku_intersection', formula_scope='country', country_metrics_allocated=False)
        run = InventoryWarningRun.objects.filter(tenant_id=actor.tenant_id, country=country,
            status__in=('ready', 'partial'), completed_at__isnull=False).order_by('-completed_at', '-pk').first()
        warning_source = InventoryWarningRow.objects.filter(run=run, sku__tenant_id=actor.tenant_id)
        if not country_wide: warning_source = warning_source.filter(sku_id__in=sku_ids)
        warnings = list(warning_source.select_related('spu', 'sku').order_by('sku_id')) if run else []
        results, summary = _warning_rows(warnings)
        alerts.append({**base, 'run_id': run.pk if run else None, 'status': ('available' if country_wide and run.status == 'ready' else 'partial') if warnings else 'unavailable',
            'source_status': run.status if warnings else None, 'results': results,
            'count': summary['total'], 'summary': summary if warnings else None,
            'coverage': dict(rows=len(warnings), expected_rows=len(warnings) if country_wide else expected),
            'updated_at': run.completed_at.isoformat() if warnings else None,
            'source_generated_at': run.completed_at.isoformat() if warnings else None})
        # Identity and scope checks above fail closed. Only optional persisted
        # replenishment-source reads/classification are isolated here, after alerts
        # have already been materialized for this country.
        try:
            job = _latest_daily(actor, country, now)
            rows = list((job.rows.all() if country_wide else job.rows.filter(sku_id__in=sku_ids)).order_by('sku_id')) if job else []
            expected = job.total if job and country_wide else expected
            counts, n, missing = classify_decisions(
                row.payload.get('business_decision') if isinstance(row.payload, dict) else None for row in rows)
            complete, known = covered_counts(counts, n, missing, expected)
            matched = bool(rows)
            full = country_wide and matched and complete is not None
            metadata = dict(status='ready' if full else 'partial' if matched else 'unavailable', scope=base['scope'],
                unit='SKU', country_metrics_allocated=False, generated_at=now.isoformat(),
                source_generated_at=job.updated_at.isoformat() if matched else None,
                coverage=dict(rows=n, classified_rows=n-missing, missing_category_rows=missing,
                    expected_rows=expected, missing_result_rows=max(0, expected-n)),
                known_counts=None if full else complete if complete is not None else known,
                basis='persisted_business_decision_v1',
                reason='正式国家结果；仓库和分类筛选不分摊国家公式。' if country_wide else '按当前可见SKU与正式国家结果求交集，未把国家公式按仓库或分类分摊。')
            replenishment.append({**base, 'status': 'available' if full else 'partial' if matched else 'unavailable',
                'source_status': 'completed' if matched else None,
                'job_id': str(job.pk) if matched else None,
                'business_counts': complete if full else None, 'business_counts_meta': metadata})
        except Exception as exc:
            from django.core.exceptions import PermissionDenied as DjangoPermissionDenied, ValidationError as DjangoValidationError
            from rest_framework.exceptions import PermissionDenied, ValidationError
            if isinstance(exc, (PermissionDenied, ValidationError, DjangoPermissionDenied, DjangoValidationError)):
                raise
            replenishment.append({**base, 'status': 'unavailable', 'source_status': None, 'job_id': None,
                'business_counts': None, 'business_counts_meta': dict(status='unavailable', scope=base['scope'],
                    unit='SKU', country_metrics_allocated=False, generated_at=now.isoformat(), source_generated_at=None,
                    coverage=dict(rows=0, classified_rows=0, missing_category_rows=None,
                        expected_rows=expected, missing_result_rows=None), known_counts=None,
                    basis='persisted_business_decision_v1', reason='补货业务计数来源暂不可用。')})
    return alerts, replenishment
