"""Warehouse/SKU full lot balance evidence; never infer FIFO."""
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.db.models import F, Window, Subquery
from django.db.models.functions import RowNumber
from django.utils.dateparse import parse_datetime
from apps.masterdata.models import CountrySiteMaster
from apps.supply_chain.inbound_movements import COUNTRY_ZONES
from .inventory_lot_models import InventoryLotEvidence


def lot_age_for(actor, params, latest):
    buckets = {key: Decimal(0) for key in ['0_30','31_60','61_90','91_180','181_plus']}
    coverage = dict(expected_qty=Decimal(0), evidence_qty=Decimal(0), reconciled_qty=Decimal(0),
                    uncovered_qty=Decimal(0), stale_evidence_qty=Decimal(0), unreconciled_qty=Decimal(0), unknown_quantity_rows=0)
    zones = {r['country_code'].upper(): r['timezone'] for r in CountrySiteMaster.objects.filter(
        tenant_id=actor.tenant_id).values('country_code','timezone')}
    zones.update(COUNTRY_ZONES)
    positions = {}
    for row in latest:
        get = row.get if isinstance(row, dict) else lambda key: getattr(row, key, None)
        provided = get('provided_quantity_fields')
        known = (provided is None and get('on_hand_qty') is not None) or (isinstance(provided,list) and 'on_hand_qty' in provided)
        qty = Decimal(str(get('on_hand_qty') or 0)) if known else Decimal(0)
        if known and qty <= 0:
            continue
        key = (get('warehouse_id'), get('internal_sku_id'))
        stamp = get('snapshot_at_utc')
        if isinstance(stamp, str):
            stamp = parse_datetime(stamp)
        business_date = None
        zone = zones.get(str(get('site_code')).upper())
        if isinstance(stamp, datetime) and zone:
            try:
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                business_date = stamp.astimezone(ZoneInfo(zone)).date()
            except ZoneInfoNotFoundError:
                pass
        position = positions.setdefault(key, {'quantity':Decimal(0),'dates':set(),'unknown':False})
        position['quantity'] += qty
        position['dates'].add(business_date)
        if not known:
            position['unknown'] = True
            coverage['unknown_quantity_rows'] += 1
    warehouse_ids = {key[0] for key in positions}
    sku_ids = {key[1] for key in positions if key[1] is not None}
    ids = InventoryLotEvidence.objects.filter(tenant_id=actor.tenant_id,
        warehouse_id__in=warehouse_ids, internal_sku_id__in=sku_ids).order_by().annotate(
        rank=Window(expression=RowNumber(),partition_by=[F('warehouse_id'),F('internal_sku_id')],
                    order_by=[F('as_of_date').desc(),F('created_at').desc(),F('pk').desc()])
        ).filter(rank=1).values('pk')
    target_dates = {day for position in positions.values() for day in position['dates'] if day is not None}
    same_day_ids = InventoryLotEvidence.objects.filter(tenant_id=actor.tenant_id,
        warehouse_id__in=warehouse_ids, internal_sku_id__in=sku_ids, as_of_date__in=target_dates).order_by().annotate(
        rank=Window(expression=RowNumber(),partition_by=[F('warehouse_id'),F('internal_sku_id'),F('as_of_date')],
                    order_by=[F('created_at').desc(),F('pk').desc()])).filter(rank=1).values('pk')
    from django.db.models import Q
    evidence_by_pair, evidence_by_day = {}, {}
    for e in InventoryLotEvidence.objects.filter(tenant_id=actor.tenant_id).filter(
            Q(pk__in=Subquery(ids))|Q(pk__in=Subquery(same_day_ids))).order_by('-as_of_date','-created_at','-pk'):
        evidence_by_pair.setdefault((e.warehouse_id,e.internal_sku_id),e)
        evidence_by_day[(e.warehouse_id,e.internal_sku_id,e.as_of_date)] = e
    details = []
    for (warehouse_id, sku_id), position in positions.items():
        qty = position['quantity']; coverage['expected_qty'] += qty
        dates = position['dates']; evidence = evidence_by_day.get((warehouse_id,sku_id,next(iter(dates)))) if len(dates)==1 else None
        evidence = evidence or evidence_by_pair.get((warehouse_id,sku_id))
        status = 'uncovered'
        if position['unknown']:
            status = 'unknown_quantity'
        elif None in dates:
            status = 'snapshot_timezone_unknown'
        elif len(dates) != 1:
            status = 'mixed_snapshot_dates'
        elif evidence:
            total = sum((Decimal(str(l['remaining_qty'])) for l in evidence.lots),Decimal(0))
            coverage['evidence_qty'] += min(qty,total)
            if evidence.as_of_date != next(iter(dates)):
                status = 'stale_evidence'; coverage['stale_evidence_qty'] += qty
            elif total != qty:
                status = 'unreconciled'; coverage['unreconciled_qty'] += qty
            else:
                status = 'reconciled'; coverage['reconciled_qty'] += qty
                for lot in evidence.lots:
                    age = (evidence.as_of_date-datetime.fromisoformat(lot['received_date']).date()).days
                    key = '0_30' if age <= 30 else '31_60' if age <= 60 else '61_90' if age <= 90 else '91_180' if age <= 180 else '181_plus'
                    buckets[key] += Decimal(str(lot['remaining_qty']))
        if status != 'reconciled':
            coverage['uncovered_qty'] += qty
        if len(details) < 50:
            details.append(dict(warehouse_id=warehouse_id,internal_sku_id=sku_id,status=status,
                                evidence_date=str(evidence.as_of_date) if evidence else None))
    expected = coverage['expected_qty']
    coverage['ratio'] = coverage['reconciled_qty']/expected if expected and not coverage['unknown_quantity_rows'] else None
    return dict(status='empty' if not positions else 'available' if not coverage['uncovered_qty'] and not coverage['unknown_quantity_rows'] else 'partial',
        basis='真实批次入库日期至证据业务日，完整余额集与同业务日仓库库存对账',
        buckets=buckets,coverage=coverage,details=details,position_count=len(positions),
        historical_gap='历史真实批次余额资料未提供的部分不推算FIFO')
