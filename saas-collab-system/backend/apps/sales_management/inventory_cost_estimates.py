"""Evidence-based unit costs for estimates; never persists accounting records."""
from decimal import Decimal, InvalidOperation
from collections import defaultdict
from zoneinfo import ZoneInfo
from django.conf import settings
from django.utils import timezone
from django.db.models import Q


def _cost(value, *, allow_zero=False):
    if value is None or isinstance(value, bool): return None
    try: amount=Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError): return None
    return amount if amount.is_finite() and (amount>=0 if allow_zero else amount>0) else None


def _currency(value):
    value=str(value or '').strip().upper()
    return 'CNY' if value=='RMB' else value


def resolve_unit_costs(tenant_id, pairs, at=None):
    """Resolve exact SKU/warehouse facts, confirmed -> monthly estimate -> reference."""
    from apps.products.models import ProductCostVersion,ProductSKU
    from apps.products.monthly_cost_models import MonthlyProductCost
    at=at or timezone.now();pairs=set(pairs);sku_ids={k[0] for k in pairs};warehouses={k[1] for k in pairs if k[1] is not None}
    # Direct human business confirmation in this project: tenant 1 costs are CNY.
    # No currency assumption is made for additional tenants.
    currencies=getattr(settings,'INVENTORY_ESTIMATE_CURRENCY_BY_TENANT',{'1':'CNY'})
    estimate_currency=_currency(currencies.get(str(tenant_id)) or currencies.get(tenant_id))
    valid_skus={r['pk']:r for r in ProductSKU.objects.filter(tenant_id=tenant_id,pk__in=sku_ids).values('pk','purchase_price')}
    versions=ProductCostVersion.objects.filter(tenant_id=tenant_id,sku__tenant_id=tenant_id,sku_id__in=valid_skus,effective_from__lte=at).filter(Q(warehouse_id__in=warehouses,warehouse__tenant_id=tenant_id)|Q(warehouse_id__isnull=True)).order_by('-effective_from','-version_no','-pk')
    confirmed={};pending={};history={}
    for row in versions:
        key=(row.sku_id,row.warehouse_id);currency=_currency(row.currency)
        if not currency: continue
        current=row.effective_to is None or row.effective_to>at
        amount=_cost(row.confirmed_cost,allow_zero=current) if row.status=='confirmed' else None
        if amount is not None:
            target=confirmed if current else history
            target.setdefault(key,dict(unit_cost=amount,currency=currency,basis='confirmed' if current else 'historical_reference',is_estimate=not current,source_id=row.pk,source_date=row.effective_from.isoformat()))
        elif row.status=='pending' and current:
            amount=_cost(row.system_cost)
            if amount is not None:pending.setdefault(key,dict(unit_cost=amount,currency=currency,basis='current_system_estimate',is_estimate=True,source_id=row.pk,source_date=row.effective_from.isoformat()))
    monthly={}
    if estimate_currency:
        month=timezone.localtime(at,ZoneInfo(getattr(settings,'MONTHLY_PRODUCT_COST_TIMEZONE','Asia/Shanghai'))).date().replace(day=1)
        for row in MonthlyProductCost.objects.filter(tenant_id=tenant_id,sku__tenant_id=tenant_id,warehouse__tenant_id=tenant_id,sku_id__in=valid_skus,warehouse_id__in=warehouses,month=month,is_complete=True,unit_cost__gt=0).order_by('-pk'):
            if _cost(row.unit_cost) is not None:
                monthly.setdefault((row.sku_id,row.warehouse_id),dict(unit_cost=row.unit_cost,currency=estimate_currency,basis='monthly_estimate',is_estimate=True,source_id=row.pk,source_date=row.month.isoformat()))
    result={}
    for key in pairs:
        if key[0] not in valid_skus:continue
        global_key=(key[0],None)
        selected=confirmed.get(key) or confirmed.get(global_key) or monthly.get(key) or pending.get(key) or pending.get(global_key) or history.get(key) or history.get(global_key)
        if selected is None and estimate_currency:
            price=_cost(valid_skus[key[0]]['purchase_price'])
            if price is not None:selected=dict(unit_cost=price,currency=estimate_currency,basis='purchase_price_reference',is_estimate=True,source_id=key[0],source_date=None)
        if selected:result[key]=dict(selected)
    return result


def value_frozen_inventory(tenant_id, rows):
    rows=list(rows);unknown=sum('on_hand_qty' not in (r.payload.get('provided_quantity_fields') or []) or r.payload.get('on_hand_qty') is None for r in rows)
    positive=[r for r in rows if 'on_hand_qty' in (r.payload.get('provided_quantity_fields') or []) and _cost(r.payload.get('on_hand_qty')) is not None]
    pairs={(r.internal_sku_id,r.payload['warehouse_id']) for r in positive if r.internal_sku_id}
    costs=resolve_unit_costs(tenant_id,pairs);totals=defaultdict(Decimal);formal=defaultdict(Decimal);estimates=defaultdict(Decimal);warehouses=defaultdict(Decimal);sources=defaultdict(int);unpriced=[];known=0
    for row in positive:
        p=row.payload;cost=costs.get((row.internal_sku_id,p['warehouse_id']))
        if not cost:
            unpriced.append(dict(warehouse_id=p['warehouse_id'],internal_sku_id=row.internal_sku_id,source_sku=p.get('source_sku'),on_hand_qty=str(p['on_hand_qty']),reason='unmapped_sku' if row.internal_sku_id is None else 'no_cost_basis'));continue
        value=Decimal(str(p['on_hand_qty']))*cost['unit_cost'];currency=cost['currency'];totals[currency]+=value;(estimates if cost['is_estimate'] else formal)[currency]+=value;warehouses[(p['warehouse_id'],currency)]+=value;sources[cost['basis']]+=1;known+=1
    amounts=lambda values:[dict(currency=k,value=str(v)) for k,v in sorted(values.items())]
    return dict(status='available' if known==len(positive) and not unknown else 'partial',calculated_at=timezone.now().isoformat(),basis='confirmed or evidence-based estimated unit cost times positive on-hand; currencies independent',contains_estimates=bool(estimates),by_currency=amounts(totals),confirmed_by_currency=amounts(formal),estimated_by_currency=amounts(estimates),source_counts=dict(sources),unpriced_rows=len(unpriced),unknown_stock_rows=unknown,unpriced_detail=dict(count=len(unpriced),quantity=str(sum((Decimal(x['on_hand_qty']) for x in unpriced),Decimal(0))),rows=unpriced),by_warehouse=[dict(warehouse_id=k[0],currency=k[1],value=str(v)) for k,v in sorted(warehouses.items())],coverage=dict(known_sku_count=known,sku_count=len(positive),ratio=known/len(positive) if positive else None),currency_basis='tenant 1 CNY explicitly confirmed by user; monthly and purchase references remain estimates')
