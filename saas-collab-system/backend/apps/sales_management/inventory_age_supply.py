"""Tenant-only read adapter; purchase production remains national, never warehouse stock."""
from collections import defaultdict
from decimal import Decimal
from django.db.models import Sum
from apps.products.models import ProductCostVersion
from apps.supply_chain.models import PurchaseLine, ShipmentLine, DispatchAllocation, InternalStockReceiptLine


def enrich_inventory(actor, rows, as_of):
    ids={r['sku_id'] for r in rows if r['sku_id']};costs=defaultdict(list)
    for c in ProductCostVersion.objects.filter(tenant_id=actor.tenant_id,sku_id__in=ids,status='confirmed',warehouse_id__in={r['warehouse_id'] for r in rows},effective_from__lte=as_of).only('pk','sku_id','warehouse_id','currency','confirmed_cost','effective_from','effective_to','version_no').order_by('-effective_from','-version_no','-pk'):
        costs[(c.sku_id,c.warehouse_id)].append(c)
    purchases=list(PurchaseLine.objects.filter(tenant_id=actor.tenant_id,sku_id__in=ids,is_active=True,order__status='confirmed',order__tenant_id=actor.tenant_id).values('pk','sku_id','quantity','order__country_code_snapshot'))
    shipped=dict(ShipmentLine.objects.filter(tenant_id=actor.tenant_id,is_active=True,shipment__status='submitted',shipment__tenant_id=actor.tenant_id,shipment__order__tenant_id=actor.tenant_id,shipment__order__status='confirmed',purchase_line_id__in=[p['pk'] for p in purchases]).values('purchase_line_id').annotate(total=Sum('quantity')).values_list('purchase_line_id','total'))
    production=defaultdict(int)
    for p in purchases:production[(p['order__country_code_snapshot'].upper(),p['sku_id'])]+=max(0,p['quantity']-shipped.get(p['pk'],0))
    received={};receipt_warehouses=defaultdict(set)
    for x in InternalStockReceiptLine.objects.filter(tenant_id=actor.tenant_id,sku_id__in=ids,receipt__tenant_id=actor.tenant_id,receipt__inbound__tenant_id=actor.tenant_id,receipt__inbound__status='confirmed',inbound_line__tenant_id=actor.tenant_id,inbound_line__shipment_line__tenant_id=actor.tenant_id).values('inbound_line__shipment_line_id','receipt__inbound__batch_id','receipt__warehouse_id').annotate(total=Sum('received_quantity')):
        key=(x['inbound_line__shipment_line_id'],x['receipt__inbound__batch_id']);received[key]=received.get(key,0)+x['total'];receipt_warehouses[key].add(x['receipt__warehouse_id'])
    transit=defaultdict(int);unknown_transit=set();groups=defaultdict(int)
    for a in DispatchAllocation.objects.filter(tenant_id=actor.tenant_id,shipment_line__sku_id__in=ids,shipment_line__tenant_id=actor.tenant_id,shipment_line__shipment__tenant_id=actor.tenant_id,shipment_line__shipment__order__tenant_id=actor.tenant_id,membership__tenant_id=actor.tenant_id,membership__batch__tenant_id=actor.tenant_id,shipment_line__is_active=True,shipment_line__shipment__status='submitted',shipment_line__shipment__order__status='confirmed',membership__active_guard=True,membership__batch__status='active',membership__batch__stage__in=['departed','arrived_port']).values('shipment_line_id','shipment_line__sku_id','shipment_line__shipment__order__country_code_snapshot','membership__batch_id','membership__batch__planned_warehouse_id').annotate(total=Sum('quantity')):
        groups[(a['shipment_line_id'],a['shipment_line__sku_id'],a['shipment_line__shipment__order__country_code_snapshot'].upper(),a['membership__batch_id'],a['membership__batch__planned_warehouse_id'])]+=a['total']
    for (line,sku,country,batch,warehouse),qty in groups.items():
        destinations=receipt_warehouses[(line,batch)]
        if len(destinations)>1:unknown_transit.add((country,sku));continue
        warehouse=next(iter(destinations)) if destinations else warehouse
        if warehouse:transit[(warehouse,sku)]+=max(0,qty-received.get((line,batch),0))
        elif qty>received.get((line,batch),0):unknown_transit.add((country,sku))
    for r in rows:
        moment=r['snapshot_at'];moment=moment if hasattr(moment,'tzinfo') else __import__('datetime').datetime.fromisoformat(moment)
        candidates=costs[(r['sku_id'],r['warehouse_id'])]
        valid=[c for c in candidates if c.effective_from<=moment and (c.effective_to is None or c.effective_to>moment)]
        c=valid[0] if valid else None
        r['stock_cost']={'amount':str(Decimal(r['on_hand'])*c.confirmed_cost) if c and c.confirmed_cost is not None else None,'currency':c.currency if c else None,'source':'confirmed_warehouse_sku_cost','as_of':moment.isoformat()}
        r['purchase_transit_qty']=transit[(r['warehouse_id'],r['sku_id'])] if r['sku_id'] and (r['country_code'],r['sku_id']) not in unknown_transit else None
        r['purchase_production_qty']=production[(r['country_code'],r['sku_id'])] if r['sku_id'] else None
        r['purchase_production_scope']='country'
        r['purchase_as_of']=as_of.isoformat()
    return rows
