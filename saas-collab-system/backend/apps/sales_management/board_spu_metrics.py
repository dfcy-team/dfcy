"""Batched optional metrics for the product SPU tab only."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.db.models import Sum, Case, When, IntegerField, Value

from django.utils import timezone
from django.db import transaction, DatabaseError
from apps.commerce.models import SalesOrderItem
from apps.commerce.supply_pipeline import summary_allowed

import logging

def metrics(stock, daily, production):
    known = [v for v in stock.values() if v is not None]
    units = sum(sum(days.values()) for days in daily.values())
    active = sum(v > 0 for days in daily.values() for v in days.values())
    weighted = sum(sum(days.values()) * sum(v > 0 for v in days.values()) for days in daily.values())
    complete = len(known) == len(stock) and bool(stock)
    matched_units = sum(sum(daily.get(k, {}).values()) for k, v in stock.items() if v is not None)
    matched_days = round(7 * sum(max(0,v) for v in known) / matched_units, 2) if matched_units > 0 else None
    return dict(
        matched_days=matched_days, production_known=len(production),
        known_production_qty=sum(production.values()) if production else None,
        active_daily=round(units / active, 2) if active else None,
        weighted_days=round(weighted / units, 2) if units else None,
        shortage_pct=round(100 * sum(v <= 0 for v in known) / len(known), 2) if known else None,
        stock_known=len(known), stock_count=len(stock),
        sellable_days=round(7 * sum(max(0,v) for v in known) / units, 2) if units and complete else None,
        production_qty=sum(production.values()) if stock and production.keys()==stock.keys() else None,
    )

def production_map(request, pairs, now):
    from django.apps import apps
    try:
        InventoryWarningRun = apps.get_model('alerts', 'InventoryWarningRun')
        InventoryWarningRow = apps.get_model('alerts', 'InventoryWarningRow')
    except LookupError:
        return {}
    tenant = request.user.tenant_id
    runs = InventoryWarningRun.objects.filter(
        tenant_id=tenant, country__tenant_id=tenant, country__country_code__in={c for c,k in pairs},
        status__in=['ready','partial'], completed_at__range=(now-timedelta(hours=24), now)
    ).select_related('country').order_by('-completed_at','-pk')
    latest = {}
    for run in runs:
        latest.setdefault(run.country_id,run)
    allowed = {r.pk:r.country.country_code for r in latest.values()
               if summary_allowed(request.user,r.country,getattr(request,'_permission_resolution_cache',None))}
    for run in latest.values():
        if run.pk in allowed:
            expires = run.completed_at + timedelta(hours=24)
            request._board_inventory_valid_until = min(expires, getattr(request, "_board_inventory_valid_until", expires))
    result = {}
    rows = InventoryWarningRow.objects.filter(run_id__in=allowed,sku_id__in={k for c,k in pairs},
        sku__tenant_id=tenant).values_list('run_id','sku_id','payload__pipeline__authorized','payload__pipeline__production_unshipped')
    for rid,sku,ok,qty in rows:
        key=(allowed[rid],sku)
        if key in result or ok is not True or qty is None:
            result[key]=None
        else:
            value=int(qty)
            result[key]=value if value>=0 and float(qty)==value else None
    return {k:v for k,v in result.items() if v is not None}

def enrich(request, groups, children, orders):
    rows=[r for g in groups.values() for bucket in g.get('product_rankings',{}).get('product_spu',{}).values()
          for r in bucket if id(r) in children]
    pairs={(c,k) for r in rows for c,k,_ in children[id(r)]}
    if not pairs:return
    now=timezone.now()
    zone=ZoneInfo("Asia/Shanghai")
    end=datetime.combine(now.astimezone(zone).date(),time.min,tzinfo=zone)
    try:
        with transaction.atomic():
            scope=orders.filter(created_at_utc__gte=end-timedelta(days=7),created_at_utc__lt=end).exclude(normalized_status='cancelled')
            facts=SalesOrderItem.objects.filter(sales_order__in=scope,internal_sku_id__in={k for c,k in pairs},
                internal_sku__tenant_id=request.user.tenant_id, sales_order__store__country_code__in={c for c,k in pairs})
            totals=defaultdict(dict)
            for item in facts.order_by().values('internal_sku_id','sales_order__store__country_code',
                    day=Case(*(When(sales_order__created_at_utc__gte=end-timedelta(days=n),then=Value(n)) for n in range(1,8)),output_field=IntegerField())).annotate(n=Sum('quantity')):
                if item['day'] is None:return
                totals[item['sales_order__store__country_code'],item['internal_sku_id']][item['day']]=int(item['n'] or 0)
    except DatabaseError:
        logging.getLogger(__name__).warning('SPU daily sales unavailable',exc_info=True)
        return
    try:
        with transaction.atomic():
            production=production_map(request,pairs,now)
    except (DatabaseError,TypeError,ValueError):
        logging.getLogger(__name__).warning('SPU production unavailable',exc_info=True)
        production={}
    for r in rows:
        stock={}
        for c,k,child in children[id(r)]:
            inv=child.get('inventory') or {}
            stock[c,k]=None if inv.get('partial') else inv.get('available_qty')
        r['inventory']['spu_metrics']=metrics(stock,{key:totals[key] for key in stock},
            {key:production[key] for key in stock if key in production})
