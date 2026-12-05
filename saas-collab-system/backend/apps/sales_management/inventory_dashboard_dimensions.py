"""Tenant-only, read-only business dimensions; shared stock is never additive."""
from django.db.models import Count, Sum, Q
from rest_framework.exceptions import ValidationError


def _platform_sales_scope(actor, items):
    """Keep whole native grant branches; never drop an unmappable restriction."""
    from apps.permissions.models import DataScope
    from apps.permissions.services import get_permission_data_scopes
    from apps.masterdata.models import CountrySiteMaster
    scopes = get_permission_data_scopes(actor, 'sales_management.view', resource_code='sales_management.sales')
    if actor.is_superuser or any(s['scope_type'] == DataScope.ScopeType.ALL for s in scopes):
        return items, False
    fields = {'store_ids': 'sales_order__store_id', 'platforms': 'sales_order__platform__platform_type',
        'platform_ids': 'sales_order__platform_id', 'regions': 'sales_order__region',
        'sku_ids': 'internal_sku_id', 'spu_ids': 'internal_sku__spu_id'}
    allowed = Q(pk__in=[])
    omitted = False
    for scope in scopes:
        config = scope.get('config') or {}
        if scope['scope_type'] != DataScope.ScopeType.CUSTOM or not isinstance(config, dict) or not config:
            omitted = True
            continue
        if set(config) - (set(fields) | {'site_ids'}):
            # Sales facts have no proven allocation to a stock warehouse.
            omitted = True
            continue
        branch = Q()
        valid = True
        for key, values in config.items():
            if not isinstance(values, list) or not values:
                valid = False
                break
            if key == 'site_ids':
                if any(type(v) is not int or v <= 0 for v in values):
                    valid = False
                    break
                countries = list(CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id,
                    pk__in=values).values_list('pk', 'country_code'))
                if {pk for pk, _ in countries} != set(values):
                    valid = False
                    break
                branch &= Q(sales_order__store__country_code__in=[code for _, code in countries])
            else:
                branch &= Q(**{fields[key] + '__in': values})
        if valid: allowed |= branch
        else: omitted = True
    return items.filter(allowed), omitted


def platform_operations(tenant_id, latest, platform=None, country=None, start=None, end=None, *, actor):
    if actor.tenant_id != tenant_id:
        raise ValidationError("Tenant scope mismatch")
    from datetime import timedelta, date
    from django.utils import timezone
    try:
        end = date.fromisoformat(str(end)) if end else timezone.localdate()
        start = date.fromisoformat(str(start)) if start else end - timedelta(days=29)
        if not 0 <= (end - start).days <= 30:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValidationError({'start_date': 'Date range must be 1 to 31 days.'})
    from apps.commerce.models import SalesOrderItem
    from apps.masterdata.models import PlatformMaster, CountrySiteMaster
    if country and not CountrySiteMaster.objects.filter(tenant_id=tenant_id, country_code__iexact=country).exists():
        raise ValidationError({'country': 'Unknown country in current tenant.'})
    platforms = PlatformMaster.objects.filter(tenant_id=tenant_id)
    if platform:
        platforms = platforms.filter(Q(code__iexact=str(platform)) | Q(platform_type__iexact=str(platform)) | Q(pk=int(platform) if str(platform).isdigit() else None))
    stock = latest.filter(tenant_id=tenant_id)
    if country:
        stock = stock.filter(warehouse__country_code__iexact=country)
    stock_skus = list(stock.filter(available_qty__gt=0).order_by().values_list('internal_sku_id', flat=True).distinct())
    items = SalesOrderItem.objects.filter(sales_order__tenant_id=tenant_id,
        sales_order__platform__tenant_id=tenant_id, sales_order__store__tenant_id=tenant_id,
        sales_order__normalized_status__in=['confirmed', 'fulfilled', 'completed'])
    items, omitted_scope = _platform_sales_scope(actor, items)
    # Platform labels are themselves scoped metadata, not a tenant directory.
    platforms = platforms.filter(pk__in=items.order_by().values('sales_order__platform_id'))
    if platform and not platforms.exists():
        raise ValidationError({'platform': '平台不存在或不在当前可见范围。'})
    if country:
        items = items.filter(sales_order__store__country_code__iexact=country)
    if start:
        items = items.filter(sales_order__business_date__gte=start)
    if end:
        items = items.filter(sales_order__business_date__lte=end)
    result = []
    for p in platforms.order_by('id'):
        rows = items.filter(sales_order__platform_id=p.pk)
        metrics = rows.aggregate(order_count=Count('sales_order_id', distinct=True), units=Sum('quantity'),
            active_sku_count=Count('internal_sku_id', distinct=True),
            covered_sku_count=Count('internal_sku_id', distinct=True, filter=Q(internal_sku_id__in=stock_skus)),
            unmapped_lines=Count('pk', filter=Q(internal_sku_id__isnull=True)))
        metrics['units'] = metrics['units'] or 0
        metrics['coverage_ratio'] = metrics['covered_sku_count'] / metrics['active_sku_count'] if metrics['active_sku_count'] else None
        metrics['sales_by_currency'] = list(rows.order_by().values('currency').annotate(amount=Sum('line_total_amount')))
        for currency in metrics['sales_by_currency']:
            currency['amount'] = str(currency['amount'])
        result.append({'platform_id': p.pk, 'platform': p.code, 'name': p.name, **metrics})
    return {'status': 'partial' if omitted_scope else 'available', 'scope': 'platform_sales', 'shared_inventory': True,
        'scope_limitation': '部分授权包含不能归属到销售事实的维度，未丢弃限制或推算销售分摊。' if omitted_scope else None,
        'inventory_warning': '可售覆盖来自国家共享库存；平台间不可加总，不代表平台独占库存。',
        'sales_basis': 'confirmed/fulfilled/completed order lines, business_date, store country',
        'start': str(start) if start else None, 'end': str(end) if end else None, 'results': result}


def intersect_persisted_rows(rows, sku_ids, sku_key='sku_id'):
    """Filter only persisted SKU rows, without allocating country demand."""
    allowed = {str(value) for value in sku_ids if value is not None}
    selected = [dict(row) for row in rows if isinstance(row, dict) and str(row.get(sku_key)) in allowed]
    return {'scope': 'persisted_sku_intersection', 'formula_scope': 'country',
        'country_metrics_allocated': False, 'matched_rows': len(selected), 'results': selected,
        'warning': '仅持久化SKU交集；国家需求与补货公式未按仓库或分类分摊。'}




def persisted_drilldown(tenant_id, latest, alerts, replenishment):
    from apps.alerts.models import InventoryWarningRow
    from apps.supply_chain.models import ReplenishmentCalculationRow
    sku_ids = set(latest.order_by().values_list('internal_sku_id', flat=True)) - {None}
    result = {'scope': 'persisted_sku_intersection', 'formula_scope': 'country',
              'country_metrics_allocated': False, 'alerts': [], 'replenishment': []}
    for section in alerts:
        run_id = section.get('run_id')
        rows = InventoryWarningRow.objects.filter(run_id=run_id, run__tenant_id=tenant_id, sku_id__in=sku_ids).filter(Q(forecast_stockout=True)|Q(key_variant_shortage=True)|Q(supply_risk=True)|Q(excess_stock=True)|Q(new_product=True))
        result['alerts'].append({'country_id': section.get('country_id'), 'run_id': run_id,
            'count': rows.count(), 'results': list(rows.values('sku_id', 'payload')[:20])})
    for section in replenishment:
        job_id = str(section.get('id') or '').removeprefix('daily:')
        from uuid import UUID
        try:
            parsed_job_id = UUID(job_id)
        except (ValueError, TypeError, AttributeError):
            parsed_job_id = None
        rows = ReplenishmentCalculationRow.objects.filter(job_id=parsed_job_id, job__tenant_id=tenant_id, sku_id__in=sku_ids) if parsed_job_id else ReplenishmentCalculationRow.objects.none()
        result['replenishment'].append({'country_id': section.get('country_id'),
            'count': rows.count(), 'results': list(rows.values('sku_id', 'sku_code', 'suggested_quantity', 'risk_level')[:20])})
    return result
