"""Monthly cost turnover over exactly the authorized inventory SKU/warehouse pairs."""
from datetime import date, timedelta
from datetime import datetime, time
from decimal import Decimal
from collections import defaultdict
from zoneinfo import ZoneInfo
from django.conf import settings
from django.utils import timezone

from django.db.models import Q
from rest_framework.exceptions import ValidationError


def turnover_for(actor, params, latest):
    from apps.products.monthly_cost_models import MonthlyProductCost
    from .inventory_capital_metrics import cost_turnover
    params = params or {}
    today = timezone.localdate(timezone=ZoneInfo(getattr(settings, "MONTHLY_PRODUCT_COST_TIMEZONE", "Asia/Shanghai")))
    default_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    def month(value):
        try:
            result = date.fromisoformat(str(value) + '-01' if len(str(value)) == 7 else str(value))
            if result.day != 1:
                raise ValueError()
            return result
        except (ValueError, TypeError):
            raise ValidationError({'period': '必须是 YYYY-MM 月度边界。'})
    start = month(params.get('period_start') or params.get('period') or default_month)
    end = month(params.get('period_end') or params.get('period') or default_month)
    if start > end or end >= today.replace(day=1):
        raise ValidationError({'period': '期间必须为已结束的连续月份。'})
    if (end.year-start.year)*12 + end.month-start.month >= 24:
        raise ValidationError({'period': '一次最多查询24个完整月份。'})
    cutover_value = getattr(settings, 'MONTHLY_PRODUCT_COST_CUTOVER_MONTH', None) or '2026-12'
    cutover = month(cutover_value)
    if start < cutover <= end:
        return {'status': 'unavailable', 'value': None, 'period_start': start.isoformat(),
                'period_end': end.isoformat(), 'cost_basis': 'mixed',
                'ledger_start_month': cutover.strftime('%Y-%m'),
                'reason': 'mixed_cost_basis_period'}
    if end < cutover:
        if actor.tenant_id != 1:
            return {'status': 'unavailable', 'value': None, 'period_start': start.isoformat(),
                'period_end': end.isoformat(), 'cost_basis': 'imported_period_cost',
                'ledger_start_month': cutover.strftime('%Y-%m'), 'reason': 'currency_confirmation_required'}
        return _imported_period_turnover(actor, start, end, latest, cutover, params)
    months = []
    current = start
    while current <= end:
        months.append(current)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    pairs = set(latest.filter(tenant_id=actor.tenant_id).exclude(internal_sku_id=None).values_list('internal_sku_id', 'warehouse_id'))
    scoped = latest.filter(tenant_id=actor.tenant_id)
    unmapped = unknown = 0
    unmapped_quantity = Decimal(0)
    fields = {f.name for f in scoped.model._meta.fields}
    if {'on_hand_qty', 'provided_quantity_fields'} <= fields:
        for r in scoped.values('internal_sku_id', 'on_hand_qty', 'provided_quantity_fields'):
            known = 'on_hand_qty' in (r['provided_quantity_fields'] or []) and r['on_hand_qty'] is not None
            unknown += int(not known)
            if r['internal_sku_id'] is None:
                unmapped += 1
                if known: unmapped_quantity += r['on_hand_qty']
    coverage = {'unmapped_rows': unmapped, 'unmapped_known_quantity': str(unmapped_quantity), 'unknown_on_hand_rows': unknown, 'discontinuous_months': 0, 'expected_pairs': len(pairs), 'expected_rows': len(pairs) * len(months),
                'present_rows': 0, 'missing_month_rows': 0, 'unfinalized_rows': 0,
                'incomplete_rows': 0, 'missing_amount_rows': 0, 'complete_pairs': 0}
    result = {'status': 'unavailable', 'value': None, 'period_start': start.isoformat(),
              'period_end': end.isoformat(), 'coverage': coverage,
              'cost_basis': 'monthly_ledger', 'ledger_start_month': cutover.strftime('%Y-%m'),
              'scope': 'authorized_current_inventory_pairs',
              'limitation': '覆盖当前授权库存 SKU 与仓库组合；历史已退出当前库存的组合不在此范围。'}
    if actor.tenant_id != 1:
        return {**result, 'reason': 'currency_confirmation_required'}
    query = Q(pk__in=[])
    grouped = defaultdict(list)
    for sku_id, warehouse_id in pairs:
        grouped[warehouse_id].append(sku_id)
    for warehouse_id, sku_ids in grouped.items():
        query |= Q(sku_id__in=sku_ids, warehouse_id=warehouse_id)
    rows = MonthlyProductCost.objects.filter(query, tenant_id=actor.tenant_id,
        sku__tenant_id=actor.tenant_id, warehouse__tenant_id=actor.tenant_id,
        month__gte=start, month__lte=end)
    if str(params.get('include_virtual', 'false')).lower() != 'true':
        rows = rows.exclude(sku__inventory_type='virtual')
    indexed = {(r.sku_id, r.warehouse_id, r.month): r for r in rows}
    opening = closing = cogs = Decimal(0)
    for sku_id, warehouse_id in pairs:
        valid = True
        for current in months:
            row = indexed.get((sku_id, warehouse_id, current))
            if row is None:
                coverage['missing_month_rows'] += 1
                valid = False
                continue
            coverage['present_rows'] += 1
            for condition, key in ((row.status != 'finalized', 'unfinalized_rows'),
                    (not row.is_complete, 'incomplete_rows'),
                    (any(getattr(row, f) is None for f in ('opening_amount', 'closing_amount', 'sales_cost_amount')), 'missing_amount_rows')):
                if condition:
                    coverage[key] += 1
                    valid = False
        for previous, following in zip(months, months[1:]):
            a = indexed.get((sku_id, warehouse_id, previous))
            b = indexed.get((sku_id, warehouse_id, following))
            if a and b and (a.closing_amount != b.opening_amount or a.closing_quantity != b.opening_quantity):
                coverage['discontinuous_months'] += 1
                valid = False
        if valid:
            coverage['complete_pairs'] += 1
            opening += indexed[sku_id, warehouse_id, start].opening_amount
            closing += indexed[sku_id, warehouse_id, end].closing_amount
            cogs += sum((indexed[sku_id, warehouse_id, m].sales_cost_amount for m in months), Decimal(0))
    if unmapped or unknown:
        return {**result, 'reason': 'inventory_mapping_or_quantity_incomplete'}
    if coverage['discontinuous_months']:
        return {**result, 'reason': 'discontinuous_months'}
    if not pairs or coverage['complete_pairs'] != len(pairs):
        return {**result, 'reason': 'monthly_cost_coverage_incomplete'}
    return {**result, **cost_turnover(cogs=cogs, opening_value=opening,
        closing_value=closing, currency='CNY', scope_matches=True),
        'sales_cost_amount': str(cogs), 'opening_amount': str(opening), 'closing_amount': str(closing)}


def _imported_period_turnover(actor, start, end, latest, cutover, params):
    """Audit imported confirmed cost coverage without inventing historical balances."""
    from apps.products.models import ProductCostVersion

    pairs = set(latest.filter(tenant_id=actor.tenant_id).exclude(
        internal_sku_id=None).values_list('internal_sku_id', 'warehouse_id'))
    business_tz = ZoneInfo(getattr(settings, 'MONTHLY_PRODUCT_COST_TIMEZONE', 'Asia/Shanghai'))
    start_at = timezone.make_aware(datetime.combine(start, time.min), timezone=business_tz)
    end_month = date(end.year + (end.month == 12), end.month % 12 + 1, 1)
    end_at = timezone.make_aware(datetime.combine(end_month, time.min), timezone=business_tz)
    versions = ProductCostVersion.objects.filter(
        tenant_id=actor.tenant_id, sku__tenant_id=actor.tenant_id,
        warehouse__tenant_id=actor.tenant_id, status='confirmed', source='import',
        confirmed_cost__isnull=False, sku_id__in={sku for sku, _ in pairs},
        effective_from__lt=end_at,
    ).filter(Q(effective_to__isnull=True) | Q(effective_to__gt=start_at))
    expected_seconds = Decimal((end_at - start_at).total_seconds()) * len(pairs)
    missing_ranges, conflicting_ranges = [], []
    missing_range_count = conflicting_range_count = 0
    covered_seconds = Decimal(0)
    matched_count = 0
    grouped = defaultdict(set)
    for sku_id, warehouse_id in pairs:
        grouped[warehouse_id].add(sku_id)
    pair_query = Q(pk__in=[])
    for warehouse_id, sku_ids in grouped.items():
        pair_query |= Q(warehouse_id=warehouse_id, sku_id__in=sku_ids)
    by_pair = defaultdict(list)
    pair_rows = versions.filter(pair_query) if grouped else versions.none()
    for row in pair_rows.order_by('effective_from', 'effective_to', 'pk'):
        by_pair[(row.sku_id, row.warehouse_id)].append(row)
    for sku_id, warehouse_id in pairs:
        candidates = []
        for row in by_pair[(sku_id, warehouse_id)]:
            left = max(start_at, row.effective_from)
            right = min(end_at, row.effective_to or end_at)
            if left >= right:
                continue
            matched_count += 1
            # Identical repeated imports represent one fact; differing facts over an
            # overlap are reported as conflicts and never resolved by recency.
            fact = (row.currency, row.confirmed_cost)
            candidates.append((left, right, fact))
        points = sorted({start_at, end_at, *(x for a,b,_ in candidates for x in (a,b))})
        for left, right in zip(points, points[1:]):
            facts = {fact for a,b,fact in candidates if a < right and b > left}
            if not facts:
                missing_range_count += 1
                if len(missing_ranges) < 20:
                    missing_ranges.append({'sku_id': sku_id, 'warehouse_id': warehouse_id,
                        'start': left.astimezone(business_tz).isoformat(), 'end': right.astimezone(business_tz).isoformat()})
            elif len(facts) > 1:
                conflicting_range_count += 1
                if len(conflicting_ranges) < 20:
                    conflicting_ranges.append({'sku_id': sku_id, 'warehouse_id': warehouse_id,
                        'start': left.astimezone(business_tz).isoformat(), 'end': right.astimezone(business_tz).isoformat()})
            else:
                covered_seconds += Decimal((right - left).total_seconds())
    coverage_status = ('empty' if not pairs else 'conflict' if conflicting_range_count
        else 'complete' if not missing_range_count else 'incomplete')
    return {'status': 'unavailable', 'value': None, 'period_start': start.isoformat(),
        'period_end': end.isoformat(), 'scope': 'authorized_current_inventory_pairs',
        'cost_basis': 'imported_period_cost', 'ledger_start_month': cutover.strftime('%Y-%m'),
        'reason': 'historical_turnover_balances_unavailable',
        'period_cost_coverage': {'status': coverage_status,
            'expected_days': str(expected_seconds / Decimal(86400)),
            'covered_days': str(covered_seconds / Decimal(86400)),
            'missing_ranges': missing_ranges, 'missing_range_count': missing_range_count,
            'conflicting_ranges': conflicting_ranges, 'conflicting_range_count': conflicting_range_count,
            'source': 'ProductCostVersion',
            'matched_version_count': matched_count}}
