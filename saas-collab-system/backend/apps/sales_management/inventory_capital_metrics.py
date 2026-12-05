"""Deterministic capital metrics; adapters must provide permission-scoped records.

No FIFO inference, FX conversion, quantity-based turnover or implicit currency.
"""
from collections import defaultdict
from decimal import Decimal


def capital_value(rows, quantity_field, *, basis):
    totals = defaultdict(Decimal)
    total = known = unknown_currency = missing_cost = 0
    for row in rows:
        total += 1
        quantity = Decimal(str(row[quantity_field]))
        if quantity < 0:
            raise ValueError('Quantity must be nonnegative')
        if row.get('unit_cost') is None:
            missing_cost += 1
            continue
        cost = Decimal(str(row['unit_cost']))
        if not cost.is_finite() or cost < 0 or not quantity.is_finite():
            raise ValueError('Cost and quantity must be finite and nonnegative')
        currency = (row.get('currency') or '').strip()
        if not currency:
            unknown_currency += 1
            continue
        known += 1
        totals[currency] += quantity * cost
    return {'status': 'available' if known == total else 'partial', 'basis': basis,
            'by_currency': [{'currency': key, 'value': str(value)} for key, value in sorted(totals.items())],
            'unknown_currency_rows': unknown_currency, 'missing_cost_rows': missing_cost,
            'coverage': {'rows': total, 'priced_rows': known, 'ratio': known / total if total else None}}


def transit_capital(rows):
    """Each row is one effective dispatched line, with cumulative valid receipts."""
    def outstanding():
        for row in rows:
            if not row.get('is_effective', False):
                continue
            remaining = Decimal(str(row['shipped_qty'])) - Decimal(str(row['received_qty']))
            if remaining < 0:
                raise ValueError('Receipts exceed shipped quantity')
            if remaining:
                yield {**row, 'outstanding_qty': remaining}
    return capital_value(outstanding(), 'outstanding_qty', basis='有效发货未收货数量 × 对应已核算单位成本；按币种分别统计')


def excess_capital(rows):
    return capital_value((row for row in rows if row.get('excess_stock') is True), 'on_hand_qty',
                         basis='正式 excess_stock 标记 SKU 的在库数量 × 有效单位成本；仅标记范围')


def cost_turnover(*, cogs, opening_value, closing_value, currency, scope_matches):
    if not scope_matches or not currency or any(v is None for v in (cogs, opening_value, closing_value)):
        return {'status': 'unavailable', 'reason': '缺少同币种同范围期间销售成本或期初期末库存成本'}
    cogs, opening_value, closing_value = map(lambda value: Decimal(str(value)), (cogs, opening_value, closing_value))
    if any(not value.is_finite() or value < 0 for value in (cogs, opening_value, closing_value)):
        raise ValueError('Cost values must be finite and nonnegative')
    average = (opening_value + closing_value) / 2
    return {'status': 'available' if average else 'unavailable', 'currency': currency,
            'value': str(cogs / average) if average else None,
            'basis': '期间销售成本 / ((期初库存成本 + 期末库存成本) / 2)'}


def transit_for(actor, params=None):
    """Read current authorized ledger and authoritative confirmed receipts.

    Existing tenant 1 ledger denomination was business-confirmed on 2026-12-03.
    Future tenants require their own confirmation. No supplier price substitution.
    """
    params = {key: params.get(key) for key in (params or {}) if params.get(key) not in (None, "")}
    if actor.tenant_id != 1:
        return {'status': 'unavailable', 'reason': 'currency_confirmation_required', 'by_currency': []}
    from apps.masterdata.models import CountrySiteMaster
    country = params.get('site_code') or params.get('country')
    if country:
        selected = CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id, country_code__iexact=country).first()
        if selected is None:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'site_code':'国家不属于当前租户。'})
        params['country_id'] = selected.pk
    if params.get('warehouse_id'):
        return {'status':'unavailable','reason':'warehouse_transit_allocation_unverified','by_currency':[],
                'limitation':'当前在途账本未证明尚未入库数量的目标仓库分配，不能把国家在途量重复归入仓库。'}
    from django.db.models import Sum, OuterRef, Subquery, F, Count
    from django.db.models.functions import Coalesce, Greatest
    from apps.supply_chain.cost_ledger import filter_entries
    from .inventory_dashboard_cost_scope import current_cost_entries
    from apps.supply_chain.models import InboundLine
    receipts = InboundLine.objects.filter(tenant=actor.tenant,
        inbound__status='confirmed', inbound__batch_id=OuterRef('cost_version__batch_id'),
        shipment_line_id=OuterRef('shipment_line_id')).order_by().values('shipment_line_id').annotate(
            qty=Sum('received_quantity')).values('qty')[:1]
    # entries_for(history=False) enforces latest owner version and excludes inactive
    # batch allocations and superseded shipment owners in SQL.
    source, omitted_scope, admitted_scope = current_cost_entries(actor)
    if not admitted_scope:
        return {'status': 'unavailable', 'reason': 'transit_scope_allocation_unverified', 'by_currency': [],
            'limitation': '当前库存授权维度无法直接归属到未入库账本，未丢弃限制或推算分摊。'}
    entries = filter_entries(source, params or {}).filter(
        shipment_line__is_active=True).annotate(_received=Coalesce(Subquery(receipts), 0))
    if params.get('category_id'):
        entries = entries.filter(shipment_line__sku__spu__category_node_id=params['category_id'])
    if str(params.get('include_virtual', 'false')).lower() != 'true':
        entries = entries.exclude(shipment_line__sku__inventory_type='virtual')
    anomalies = entries.filter(_received__gt=F('quantity')).count()
    from apps.supply_chain.cost_ledger import fingerprints_for_entries
    pending = list(entries.filter(quantity__gt=F('_received')))
    fingerprints = fingerprints_for_entries(pending)
    total = Decimal(0)
    counts = dict(missing_cost=0, estimated=0, recalculation_required=0)
    quantity = priced_quantity = priced = 0
    for entry in pending:
        remaining = entry.quantity - entry._received
        quantity += remaining
        version = entry.cost_version
        key = ('batch', version.batch_id) if version.batch_id else ('shipment', version.shipment_id)
        if fingerprints.get(key) != version.input_fingerprint:
            counts['recalculation_required'] += 1
        elif version.state != 'confirmed':
            counts['estimated'] += 1
        elif entry.shipped_unit_cost is None:
            counts['missing_cost'] += 1
        else:
            total += entry.shipped_unit_cost * remaining
            priced += 1
            priced_quantity += remaining
    return {'status': 'available' if priced == len(pending) and not omitted_scope else 'partial',
        'scope_limitation': '仅汇总可直接归属到未入库账本的完整授权分支。' if omitted_scope else None,
        'currency': 'CNY',
        'currency_basis': '业务确认：2026-12-03 当前供应链成本账本统一人民币',
        'by_currency': [{'currency': 'CNY', 'value': str(total)}] if priced else [],
        'scope': 'authorized_current_cost_ledger',
        'basis': '当前有效且输入指纹一致的已确认成本 shipped_unit_cost × 发货减已确认收货数量',
        'unknown_currency_rows': 0,
        'missing_cost_rows': counts['missing_cost'],
        'excluded_rows': counts,
        'coverage': {'rows': len(pending), 'outstanding_quantity': quantity,
                     'priced_rows': priced, 'priced_quantity': priced_quantity,
                     'ratio': priced / len(pending) if pending else None,
                     'quantity_ratio': priced_quantity / quantity if quantity else None,
                     'denominator': '当前权限筛选账本中发货数量大于已确认收货数量的行；超收行另列排除'},
        'constraint_violations': {'receipts_exceed_shipped': anomalies},
        'limitation': '未进入当前成本账本的发货不在覆盖范围；空成本、暂估、过期成本及超收不计金额。'}



def excess_for(actor, country_ids, latest):
    """Intersect current permission-scoped inventory with latest formal warning runs."""
    from apps.alerts.models import InventoryWarningRun, InventoryWarningRow
    from apps.masterdata.models import CountrySiteMaster
    from .inventory_dashboard import _cost_summary
    # The caller's latest queryset is the authoritative permission boundary. A
    # requested country is eligible only when that queryset actually exposes it.
    requested = set(country_ids or ())
    visible_codes = set(latest.order_by().values_list('site_code', flat=True).distinct())
    countries = CountrySiteMaster.objects.filter(tenant=actor.tenant, pk__in=requested)
    allowed = [(country.pk, country.country_code) for country in countries
               if country.country_code in visible_codes]
    marked = set()
    runs = []
    matched_runs = []
    for country_id, country_code in allowed:
        visible_skus = latest.filter(site_code=country_code).order_by().values('internal_sku_id')
        run = InventoryWarningRun.objects.filter(tenant=actor.tenant, country_id=country_id,
            status__in=['ready', 'partial'], completed_at__isnull=False).order_by('-completed_at', '-pk').first()
        if run:
            runs.append(run.pk)
            sku_ids = set(InventoryWarningRow.objects.filter(run=run, excess_stock=True,
                sku_id__in=visible_skus).values_list('sku_id', flat=True))
            if sku_ids:
                matched_runs.append(run.pk)
                marked.update((country_code, sku_id) for sku_id in sku_ids)
    from django.db.models import Q
    pair_filter = Q(pk__in=[])
    for country_code, sku_id in marked:
        pair_filter |= Q(site_code=country_code, internal_sku_id=sku_id)
    result = _cost_summary(latest.filter(pair_filter), actor)
    result.update(scope='current_filtered_inventory_intersect_latest_formal_excess_stock',
                  warning_run_ids=matched_runs, marked_sku_count=len(marked))
    if not runs:
        result.update(status='unavailable', reason='当前授权国家没有正式预警结果')
    return result


def observation_age_for(source, latest):
    """First positive snapshot observation, never batch age or FIFO."""
    from django.db.models import Min, OuterRef, Subquery
    from django.utils import timezone
    first = source.filter(tenant_id=OuterRef('tenant_id'), warehouse_id=OuterRef('warehouse_id'),
        internal_sku_id=OuterRef('internal_sku_id'), on_hand_qty__gt=0).order_by().values(
        'tenant_id', 'warehouse_id', 'internal_sku_id').annotate(first=Min('snapshot_at_utc')).values('first')[:1]
    buckets = {'0_30': 0, '31_90': 0, '91_plus': 0, 'unknown': 0}
    rows = latest.filter(on_hand_qty__gt=0).annotate(_first=Subquery(first))
    count = 0
    for row in rows.values('on_hand_qty', '_first').iterator(chunk_size=1000):
        count += 1
        days = (timezone.now().date() - row['_first'].date()).days if row['_first'] else None
        key = 'unknown' if days is None else '0_30' if days <= 30 else '31_90' if days <= 90 else '91_plus'
        buckets[key] += row['on_hand_qty']
    return {'status': 'available' if count else 'empty', 'basis': '首次正库存快照观察距今天数',
        'is_batch_age': False, 'buckets_quantity': buckets, 'coverage': {'rows': count},
        'limitation': '观察龄不是现存批次库龄；清零后重新入库不会重置首次观察日期。'}


def extra_capital(actor, params, latest, country_ids, source=None):
    from .inventory_turnover import turnover_for
    from .inventory_lot_age import lot_age_for
    return {'transit': transit_for(actor, params), 'excess': excess_for(actor, country_ids, latest),
        'observation_age': observation_age_for(source, latest) if source is not None else {
            'status': 'unavailable', 'reason': '需要同权限历史库存快照source', 'is_batch_age': False},
        'turnover': turnover_for(actor, params, latest),
        'lot_age': lot_age_for(actor, params, latest)}
