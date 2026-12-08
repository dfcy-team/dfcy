"""Shared published-batch reader. Caller retains its own menu permission checks."""
import hashlib,json
from django.core import signing
from django.db import transaction
from django.utils import timezone
from .published_inventory_models import InventoryPublishedBatch as Batch,InventoryPublishedRow as Row

@transaction.atomic
def publish_complete_run(*,tenant_id,warehouse_id,run_id,expected_count=None,evidence_reference=""):
    from apps.masterdata.models import WarehouseMaster
    from apps.integrations.models import SyncRun
    from .models import InventorySnapshot
    WarehouseMaster.objects.select_for_update().get(pk=warehouse_id,tenant_id=tenant_id)
    run=SyncRun.objects.select_related('sync_job__integration_config').get(pk=run_id,tenant_id=tenant_id,sync_job__tenant_id=tenant_id,sync_job__integration_config__tenant_id=tenant_id)
    if run.status!='success' or not run.finished_at or run.sync_job.resource_type!='inventory_snapshot':
        raise ValueError('A completed successful inventory run is required')
    platform=run.sync_job.integration_config.platform
    existing=Batch.objects.filter(tenant_id=tenant_id,warehouse_id=warehouse_id,source_run=run).first()
    if existing:
        if not existing.published or existing.platform!=platform:raise ValueError('Inconsistent existing publication')
        return existing
    evidence_reference=evidence_reference or 'completed-sync-run:'+str(run.pk)
    source=InventorySnapshot.objects.filter(tenant_id=tenant_id,source_run=run,warehouse_id=warehouse_id)
    if source.filter(internal_sku__isnull=False).exclude(internal_sku__tenant_id=tenant_id).exists():raise ValueError('Foreign SKU reference in source batch')
    from django.db.models import Window,F
    from django.db.models.functions import RowNumber
    ranked=source.annotate(rank=Window(expression=RowNumber(),partition_by=[F('source_sku')],order_by=[F('snapshot_at_utc').desc(),F('pk').desc()])).filter(rank=1)
    facts=[]
    for row in ranked.order_by('source_sku').iterator(chunk_size=500):
        payload={name:getattr(row,name) for name in ['site_code','warehouse_id','source_sku','internal_sku_id','on_hand_qty','available_qty','reserved_qty','in_transit_qty','pending_putaway_qty','defective_qty','provided_quantity_fields']}
        payload.update(source_snapshot_id=row.pk,snapshot_at_utc=row.snapshot_at_utc.isoformat())
        facts.append(payload)
    scope=(run.masked_log or {}).get('inventory_warehouse_scope',{})
    explicit=scope.get('warehouse_ids',[]) if scope.get('version')=='internal-warehouse-master-v1' else []
    if not facts and warehouse_id not in explicit:raise ValueError('Empty run has no explicit frozen warehouse mapping')
    digest=hashlib.sha256(json.dumps(facts,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    batch=Batch.objects.create(tenant_id=tenant_id,warehouse_id=warehouse_id,platform=platform,source_run=run,completed_at=run.finished_at,evidence_reference=evidence_reference,row_count=len(facts),content_hash=digest)
    Row.objects.bulk_create([Row(batch=batch,source_sku=x['source_sku'],internal_sku_id=x['internal_sku_id'],payload=x) for x in facts],batch_size=300)
    Batch.objects.filter(pk=batch.pk).update(published=True)
    batch.published=True
    return batch

def select_batches(*,tenant_id,warehouse_ids,platform,cutoff=None,allowed_batch_ids=None):
    from apps.masterdata.models import WarehouseMaster
    requested=set(warehouse_ids)
    if len(requested)>1000:raise ValueError("Warehouse scope exceeds bounded limit")
    if set(WarehouseMaster.objects.filter(tenant_id=tenant_id,pk__in=requested).values_list('pk',flat=True))!=requested:raise ValueError('Foreign warehouse scope')
    q=Batch.objects.filter(tenant_id=tenant_id,warehouse_id__in=requested,platform=platform,published=True)
    if allowed_batch_ids is not None:q=q.filter(pk__in=allowed_batch_ids)
    if cutoff is not None:
        if timezone.is_naive(cutoff):raise ValueError('Historical cutoff must be timezone-aware')
        q=q.filter(completed_at__lte=cutoff)
    from django.db.models import Window,F
    from django.db.models.functions import RowNumber
    selected={}
    q=q.annotate(rank=Window(expression=RowNumber(),partition_by=[F('warehouse_id')],order_by=[F('completed_at').desc(),F('pk').desc()])).filter(rank=1)
    for batch in q:
        selected.setdefault(batch.warehouse_id,batch)
    token=signing.dumps({'tenant':tenant_id,'platform':platform,'resource':'inventory_snapshot','warehouses':sorted(requested),'batches':[b.pk for b in selected.values()]},salt='inventory-published-batches-v1')
    from .published_inventory_models import InventoryBatchBuildAttempt as Attempt
    attempts=Attempt.objects.filter(tenant_id=tenant_id,warehouse_id__in=requested).annotate(rank=Window(expression=RowNumber(),partition_by=[F('warehouse_id')],order_by=[F('created_at').desc(),F('pk').desc()])).filter(rank=1)
    latest_attempt={a.warehouse_id:a for a in attempts}
    states={w:('missing' if w not in selected else 'stale' if w in latest_attempt and latest_attempt[w].status in {'failed','queued','running'} and latest_attempt[w].created_at>selected[w].published_at else 'published') for w in requested}
    return {'warehouse_states':states,'token':token,'selected_batch_ids':[b.pk for b in selected.values()],'missing_warehouse_ids':sorted(requested-set(selected)),'completed_at':{k:b.completed_at for k,b in selected.items()},'age_seconds':{k:max(0,(timezone.now()-b.completed_at).total_seconds()) for k,b in selected.items()}}

def read_frozen(*,tenant_id,authorized_warehouse_ids,platform,token,include_virtual=False,authorized_sku_ids=None,category_id=None):
    authorized_warehouse_ids=set(authorized_warehouse_ids)
    decoded=signing.loads(token,salt='inventory-published-batches-v1',max_age=3600)
    if decoded['platform']!=platform or decoded['resource']!='inventory_snapshot' or decoded['tenant']!=tenant_id or not set(decoded['warehouses'])<=set(authorized_warehouse_ids):raise ValueError('Frozen scope is no longer authorized')
    batches=Batch.objects.filter(tenant_id=tenant_id,warehouse_id__in=authorized_warehouse_ids,platform=platform,pk__in=decoded['batches'],published=True)
    if batches.count()!=len(decoded['batches']):raise ValueError('Invalid frozen selection')
    rows=Row.objects.filter(batch__in=batches)
    from apps.products.models import ProductSKU
    if authorized_sku_ids is not None:
        from django.db.models import Q
        allowed=ProductSKU.objects.filter(tenant_id=tenant_id,pk__in=authorized_sku_ids).values('pk')
        rows=rows.filter(Q(internal_sku_id__in=allowed)|Q(internal_sku_id__isnull=True))
    if category_id is not None:
        rows=rows.filter(internal_sku_id__in=ProductSKU.objects.filter(tenant_id=tenant_id,spu__category_node_id=category_id).values('pk'))
    if not include_virtual:
        rows=rows.exclude(internal_sku_id__in=ProductSKU.objects.filter(tenant_id=tenant_id,inventory_type='virtual').values('pk'))
    return rows

def select_daily_batches(*,tenant_id,warehouse_ids,platform,days):
    from datetime import datetime,time,timedelta,timezone as utc
    if len(days)>31:raise ValueError('At most 31 daily boundaries per call')
    return {day.isoformat():select_batches(tenant_id=tenant_id,warehouse_ids=warehouse_ids,platform=platform,cutoff=datetime.combine(day+timedelta(days=1),time.min,tzinfo=utc.utc)-timedelta(microseconds=1)) for day in days}

def quality_and_provenance(rows):
    totals={name:0 for name in ['on_hand_qty','available_qty','reserved_qty','in_transit_qty']}
    unknown={name:0 for name in totals};unmapped=0;batch_ids=set()
    for row in rows.iterator(chunk_size=500):
        batch_ids.add(row.batch_id);payload=row.payload;provided=set(payload.get('provided_quantity_fields') or [])
        unmapped+=int(row.internal_sku_id is None)
        for name in totals:
            if name in provided and payload.get(name) is not None:totals[name]+=payload[name]
            else:unknown[name]+=1
    return {'known_quantity_totals':totals,'unknown_quantity_rows':unknown,'unmapped_rows':unmapped,'selected_batch_ids':sorted(batch_ids),'basis':'whole-published-warehouse-batch; unknown quantities are not inferred as zero'}

def reading_readiness(*,tenant_id,warehouse_ids,platform,cutoff=None):
    from django.conf import settings
    selected=select_batches(tenant_id=tenant_id,warehouse_ids=warehouse_ids,platform=platform,cutoff=cutoff)
    enabled=getattr(settings,'INVENTORY_PUBLIC_BATCH_READ_ENABLED',False) is True
    ready=bool(selected['selected_batch_ids']) and not selected['missing_warehouse_ids']
    return {'enabled':enabled,'ready':ready,'mode':'published_complete_warehouse_batches','selected_batch_ids':selected['selected_batch_ids'],'missing_warehouse_ids':selected['missing_warehouse_ids'],'warehouse_states':selected['warehouse_states'],'selection_token':selected['token'] if enabled and ready else None}
