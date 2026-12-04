"""Candidate module installed beside dashboard.py; read-only report endpoints."""
from io import BytesIO
from django.db.models import F, Q, Sum, Count, OuterRef, Subquery, IntegerField, Value
from django.db.models.functions import Coalesce, Greatest, Least
from django.http import FileResponse
from rest_framework import serializers
from rest_framework.response import Response
from .dashboard import scope, _lines, _shipment_lines
from .dates import business_date
from .models import DispatchAllocation, InboundLine, InboundShortageTermination, ShipmentLine, BusinessEvent, InboundOrder
from .views import InternalAPI

STAGES = ('purchase_unshipped','shipment_unallocated','allocated_unshipped','in_transit','arrived_port','pending_receipt','pending_inbound_orders','overdue_eta','missing_eta')
class ReportQuery(serializers.Serializer):
    stage = serializers.ChoiceField(choices=STAGES)
    country_id = serializers.IntegerField(required=False, min_value=1)
    supplier_id = serializers.IntegerField(required=False, min_value=1)
    search = serializers.CharField(required=False, max_length=100)
    sku = serializers.CharField(required=False, max_length=100)
    document_from = serializers.DateField(required=False)
    document_to = serializers.DateField(required=False)
    overdue = serializers.BooleanField(required=False)
    limit = serializers.IntegerField(default=50, min_value=1, max_value=200)
    offset = serializers.IntegerField(default=0, min_value=0)
    export = serializers.BooleanField(default=False)

    def validate(self, data):
        if 'overdue' not in self.initial_data:
            data.pop('overdue', None)
        if 'overdue' in data and data['stage'] in ('purchase_unshipped','shipment_unallocated'):
            raise serializers.ValidationError({'overdue':'No contractual due-date field is recorded for purchase/shipment lines.'})
        return data

def report_query(actor, params):
    _, orders, _, shipments, batches, inbounds = scope(actor, params.get('country_id'))
    stage = params['stage']
    if stage == 'purchase_unshipped':
        qs, owner, qty = _lines(orders).filter(remaining__gt=0), 'order__', 'remaining'
        sku = ''
    elif stage == 'shipment_unallocated':
        qs, owner, qty = _shipment_lines(shipments).filter(remaining__gt=0), 'shipment__order__', 'remaining'
        sku = ''
    elif stage in ('overdue_eta','missing_eta'):
        qs = batches.exclude(stage='arrived_warehouse')
        qs = qs.filter(expected_warehouse_date__lt=business_date()) if stage == 'overdue_eta' else qs.filter(expected_warehouse_date__isnull=True)
        return document_filters(qs, params, 'batch'), None, None
    elif stage == 'pending_inbound_orders':
        return document_filters(inbounds.filter(status='draft'), params, 'inbound'), None, None
    else:
        states = dict(allocated_unshipped='unmarked', in_transit='departed', arrived_port='arrived_port', pending_receipt='arrived_warehouse')
        qs = DispatchAllocation.objects.filter(membership__batch__in=batches, membership__active_guard=True, shipment_line__is_active=True, shipment_line__shipment__status='submitted', membership__batch__stage=states[stage])
        owner, sku, qty = 'shipment_line__shipment__order__', 'shipment_line__', 'quantity'
        if stage == 'pending_receipt':
            received = InboundLine.objects.filter(inbound__batch_id=OuterRef('membership__batch_id'),shipment_line_id=OuterRef('shipment_line_id'),inbound__status='confirmed',received_quantity__isnull=False).values('shipment_line_id').annotate(n=Sum(Least('received_quantity','expected_quantity'))).values('n')
            terminated = InboundShortageTermination.objects.filter(batch_id=OuterRef('membership__batch_id'),shipment_line_id=OuterRef('shipment_line_id')).values('shipment_line_id').annotate(n=Sum('quantity')).values('n')
            qs = qs.annotate(remaining=Greatest(F('quantity')-Coalesce(Subquery(received,output_field=IntegerField()),Value(0))-Coalesce(Subquery(terminated,output_field=IntegerField()),Value(0)),Value(0))).filter(remaining__gt=0)
            qty = 'remaining'
    if 'overdue' in params:
        qs = qs.filter(membership__batch__expected_warehouse_date__lt=business_date()) if params['overdue'] else qs.exclude(membership__batch__expected_warehouse_date__lt=business_date())
    if params.get('supplier_id'): qs = qs.filter(**{owner+'supplier_id':params['supplier_id']})
    if params.get('search'): qs = qs.filter(Q(**{owner+'number__icontains':params['search']}) | Q(**{owner+'reference_number__icontains':params['search']}))
    if params.get('sku'): qs = qs.filter(Q(**{sku+'sku_code_snapshot__icontains':params['sku']}) | Q(**{sku+'sku__legacy_sku_code__icontains':params['sku']}) | Q(**{sku+'product_name_snapshot__icontains':params['sku']}))
    for key, lookup in [('document_from','gte'),('document_to','lte')]:
        if params.get(key): qs = qs.filter(**{owner+'order_date__'+lookup:params[key]})
    return qs, (owner, sku), qty

class DashboardReport(InternalAPI):
    def get(self, request):
        serializer = ReportQuery(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        p = serializer.validated_data
        qs, paths, qty = report_query(request.user, p)
        if paths:
            owner, sku = paths
            totals = qs.aggregate(quantity=Sum(qty), documents=Count(owner+'id',distinct=True), suppliers=Count(owner+'supplier_id',distinct=True))
            fields = {'country_id':owner+'country_id','country_name':owner+'country__name','supplier_name':owner+'supplier__name','order_id':owner+'id','status':owner+'status','order_number':owner+'number','reference_number':owner+'reference_number','supplier_id':owner+'supplier_id','order_date':owner+'order_date','sku':sku+'sku_code_snapshot','legacy_sku':sku+'sku__legacy_sku_code','name':sku+'product_name_snapshot','sku_id':sku+'sku_id','current_qty':sku+'quantity','report_quantity':qty}
            if p['stage'] == 'purchase_unshipped': fields['shipped_qty'] = 'shipped'
            rows = qs.order_by('pk').values('pk', **{'_r_'+k:F(v) for k,v in fields.items()})
        else:
            totals = document_totals(request.user,qs,p['stage'])
            prefix = 'batch__' if p['stage'] == 'pending_inbound_orders' else ''
            document_fields = {'country_name':F(prefix+'country__name'),'report_stage':F(prefix+'stage'),'due_date':F(prefix+'expected_warehouse_date'),'document_date':F('created_at')}
            if prefix: document_fields['country_id'] = F(prefix+'country_id')
            rows = qs.order_by('pk').values('pk','number', *([] if prefix else ['country_id']), **document_fields)
            totals['metric_unit'] = 'documents'
        count = qs.count()
        if p['export']:
            from openpyxl import Workbook
            from .documents import _xlsx
            wb = Workbook(write_only=True); sheet = wb.create_sheet('Details')
            columns = None
            for row in export_rows(request.user, rows, p['stage']):
                if columns is None: columns = list(row); sheet.append(columns)
                sheet.append([safe_cell(row[k]) for k in columns])
            stream = BytesIO(_xlsx(wb)); stream.seek(0)
            return FileResponse(stream,as_attachment=True,filename='supply-dashboard-report.xlsx')
        page = [normalize_row(row) for row in rows[p['offset']:p['offset']+p['limit']]]
        if p['stage'] == 'purchase_unshipped': page = purchase_rows(request.user, page)
        elif not paths: page = document_rows(request.user,page,p['stage'])
        return Response({'data':{'stage':p['stage'],'count':count,'totals':totals,'results':page}})

def safe_cell(value):
    if hasattr(value,'tzinfo') and value.tzinfo is not None: value = value.isoformat()
    if isinstance(value,(list,tuple)): value = ', '.join(str(x) for x in value)
    return "'"+value if isinstance(value,str) and value.startswith(('=','+','-','@')) else value


def document_filters(qs, params, kind):
    # Correlated membership is constrained to the already actor-scoped document set.
    prefix = 'batch__' if kind == 'inbound' else ''
    if params.get('search'):
        qs = qs.filter(number__icontains=params['search'])
    for key, lookup in [('document_from','gte'),('document_to','lte')]:
        if params.get(key):
            qs = qs.filter(**{prefix+'created_at__date__'+lookup:params[key]})
    if 'overdue' in params:
        condition = Q(**{prefix+'expected_warehouse_date__lt':business_date()})
        qs = qs.filter(condition) if params['overdue'] else qs.exclude(condition)
    if params.get('supplier_id') or params.get('sku'):
        allocations = DispatchAllocation.objects.filter(membership__active_guard=True)
        if params.get('supplier_id'):
            allocations = allocations.filter(shipment_line__shipment__order__supplier_id=params['supplier_id'])
        if params.get('sku'):
            allocations = allocations.filter(Q(shipment_line__sku_code_snapshot__icontains=params['sku']) | Q(shipment_line__sku__legacy_sku_code__icontains=params['sku']))
        qs = qs.filter(**{prefix+'id__in':allocations.values('membership__batch_id')})
    return qs


def purchase_rows(actor, rows):
    rows = list(rows)
    ids = [r['pk'] for r in rows]
    # Restrict audit lookup by both tenant and the already authorized purchase IDs.
    from .models import PurchaseLine
    order_ids = dict(PurchaseLine.objects.filter(pk__in=ids,tenant_id=actor.tenant_id).values_list('pk','order_id'))
    audit = {}
    for event in BusinessEvent.objects.filter(tenant_id=actor.tenant_id, aggregate_type='purchaseorder',aggregate_id__in=set(order_ids.values())).order_by('pk').values_list('payload',flat=True):
        for item in event.get('termination_rows',[]):
            key = item.get('id')
            if key in ids:
                old = audit.setdefault(key, {'original_qty':item.get('quantity'),'terminated_qty':0})
                old['terminated_qty'] += item.get('terminated',0)
    draft = dict(ShipmentLine.objects.filter(purchase_line_id__in=ids,shipment__tenant_id=actor.tenant_id,is_active=True,shipment__status='draft').values('purchase_line_id').annotate(n=Sum('quantity')).values_list('purchase_line_id','n'))
    for row in rows:
        row.update(audit.get(row['pk'],{'original_qty':None,'terminated_qty':None}))
        row['termination_evidence'] = 'recorded' if row['pk'] in audit else 'not_recorded'
        row['draft_qty'] = draft.get(row['pk'],0)
        row.setdefault('shipped_qty', row['current_qty'] - row['report_quantity'])
        row['image_url'] = f"/api/internal/supply-chain/v2/purchase-orders/{row['order_id']}/skus/{row['sku_id']}/image/"
        row['due_date'] = None
    return rows

def export_rows(actor, rows, stage):
    # Enrich bounded chunks, keeping export memory independent of total rows.
    chunk = []
    for row in rows.iterator(chunk_size=500):
        chunk.append(normalize_row(row))
        if len(chunk) == 500:
            yield from enrich_rows(actor,chunk,stage)
            chunk = []
    if chunk: yield from enrich_rows(actor,chunk,stage)


def enrich_rows(actor, rows, stage):
    if stage == 'purchase_unshipped': return purchase_rows(actor,rows)
    if stage in ('overdue_eta','missing_eta','pending_inbound_orders'): return document_rows(actor,rows,stage)
    return rows

def document_rows(actor, rows, stage):
    _, _, _, shipments, _, _ = scope(actor)
    ids = [row['pk'] for row in rows]
    if stage == 'pending_inbound_orders':
        batch_ids = dict(InboundOrder.objects.filter(pk__in=ids,tenant_id=actor.tenant_id).values_list('pk','batch_id'))
    else: batch_ids = {pk:pk for pk in ids}
    links = {}
    allocations = DispatchAllocation.objects.filter(membership__batch_id__in=set(batch_ids.values()),membership__active_guard=True,shipment_line__shipment__in=shipments)
    for item in allocations.values('membership__batch_id','shipment_line__shipment__order__number','shipment_line__shipment__number','shipment_line__shipment__order__supplier__name','quantity'):
        links.setdefault(item['membership__batch_id'],[]).append(item)
    if stage == 'pending_inbound_orders':
        links = {}
        for item in InboundLine.objects.filter(inbound_id__in=ids,shipment_line__shipment__in=shipments).values('inbound_id','shipment_line__shipment__order__number','shipment_line__shipment__number','shipment_line__shipment__order__supplier__name','expected_quantity'):
            item['quantity'] = item['expected_quantity']
            links.setdefault(item['inbound_id'],[]).append(item)
    for row in rows:
        related = links.get(row['pk'] if stage == 'pending_inbound_orders' else batch_ids.get(row['pk']),[])
        row['suppliers'] = sorted({x['shipment_line__shipment__order__supplier__name'] for x in related})
        row['order_numbers'] = sorted({x['shipment_line__shipment__order__number'] for x in related})
        row['shipment_numbers'] = sorted({x['shipment_line__shipment__number'] for x in related})
        row['supplier_name'] = ', '.join(sorted({x['shipment_line__shipment__order__supplier__name'] for x in related}))
        row['order_number'] = ', '.join(sorted({x['shipment_line__shipment__order__number'] for x in related}))
        row['shipment_number'] = ', '.join(sorted({x['shipment_line__shipment__number'] for x in related}))
        row['allocated_quantity'] = sum(x['quantity'] for x in related)
        if stage == 'pending_inbound_orders': row['expected_quantity'] = row['allocated_quantity']
    return rows


def normalize_row(row):
    return {key[3:] if key.startswith('_r_') else key:value for key,value in row.items()}


def document_totals(actor, qs, stage):
    _, _, _, shipments, _, _ = scope(actor)
    if stage == 'pending_inbound_orders':
        lines = InboundLine.objects.filter(inbound__in=qs,shipment_line__shipment__in=shipments)
        result = lines.aggregate(quantity=Sum('expected_quantity'),suppliers=Count('shipment_line__shipment__order__supplier_id',distinct=True))
    else:
        lines = DispatchAllocation.objects.filter(membership__batch__in=qs,membership__active_guard=True,shipment_line__is_active=True,shipment_line__shipment__in=shipments)
        result = lines.aggregate(quantity=Sum('quantity'),suppliers=Count('shipment_line__shipment__order__supplier_id',distinct=True))
    result['quantity'] = result['quantity'] or 0
    result['documents'] = qs.count()
    return result
