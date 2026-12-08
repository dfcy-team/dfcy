"""Explicit multi-source warehouse reader; legacy platform readers are unchanged."""
from datetime import datetime,time,timedelta,timezone as utc
from django.core import signing
from django.db.models import F,Window,Q
from django.db.models.functions import RowNumber
from django.utils import timezone
from .published_inventory_models import InventoryPublishedBatch as Batch
from .inventory_batch_reading import read_frozen

SOURCE_SCOPE='warehouse_sources_v1'
SALT='inventory-workbench-multi-source-v1'

def _scope(platform):
    if platform!=SOURCE_SCOPE:raise ValueError('Explicit warehouse source scope required')

def select_warehouse_batches(*,tenant_id,warehouse_ids,platform,cutoff=None,allowed_source_pairs=None):
    _scope(platform)
    from apps.masterdata.models import WarehouseMaster
    requested=set(warehouse_ids)
    if len(requested)>1000:raise ValueError('Warehouse scope exceeds bounded limit')
    if set(WarehouseMaster.objects.filter(tenant_id=tenant_id,pk__in=requested).values_list('pk',flat=True))!=requested:raise ValueError('Foreign warehouse scope')
    q=Batch.objects.filter(tenant_id=tenant_id,warehouse_id__in=requested,published=True)
    if allowed_source_pairs is not None:
        pairs={(int(w),str(source)) for w,source in allowed_source_pairs}
        if any(w not in requested or not source for w,source in pairs):raise ValueError('Invalid authorized source pairs')
        source_filter=Q(pk__in=[])
        for warehouse_id,source in sorted(pairs):source_filter|=Q(warehouse_id=warehouse_id,platform=source)
        q=q.filter(source_filter)
    if cutoff is not None:
        if timezone.is_naive(cutoff):raise ValueError('Historical cutoff must be timezone-aware')
        q=q.filter(completed_at__lte=cutoff)
    # One warehouse position, irrespective of how many source integrations exist.
    q=q.annotate(rank=Window(expression=RowNumber(),partition_by=[F('warehouse_id')],order_by=[F('completed_at').desc(),F('pk').desc()])).filter(rank=1)
    selected={b.warehouse_id:b for b in q}
    groups={}
    for batch in selected.values():groups.setdefault(batch.platform,[]).append(batch.pk)
    tokens={source:signing.dumps({'tenant':tenant_id,'platform':source,'resource':'inventory_snapshot','warehouses':sorted(requested),'batches':sorted(ids)},salt='inventory-published-batches-v1') for source,ids in groups.items()}
    token=signing.dumps({'tenant':tenant_id,'scope':SOURCE_SCOPE,'warehouses':sorted(requested),'batches':sorted(b.pk for b in selected.values()),'sources':tokens},salt=SALT)
    return {'warehouse_states':{w:'published' if w in selected else 'missing' for w in requested},'warehouse_sources':{w:b.platform for w,b in selected.items()},'token':token,'selected_batch_ids':sorted(b.pk for b in selected.values()),'missing_warehouse_ids':sorted(requested-set(selected)),'completed_at':{w:b.completed_at for w,b in selected.items()},'age_seconds':{w:max(0,(timezone.now()-b.completed_at).total_seconds()) for w,b in selected.items()}}

def read_warehouse_frozen(*,tenant_id,authorized_warehouse_ids,platform,token,include_virtual=False,authorized_sku_ids=None,category_id=None,authorized_source_pairs=None):
    _scope(platform)
    authorized=set(authorized_warehouse_ids);d=signing.loads(token,salt=SALT,max_age=3600)
    if d['tenant']!=tenant_id or d['scope']!=SOURCE_SCOPE or not set(d['warehouses'])<=authorized:raise ValueError('Frozen warehouse scope is no longer authorized')
    expected=set(d['batches']);batches=list(Batch.objects.filter(pk__in=expected,tenant_id=tenant_id,warehouse_id__in=authorized,published=True).values('pk','warehouse_id','platform'))
    if len(batches)!=len(expected) or len({b['warehouse_id'] for b in batches})!=len(batches):raise ValueError('Invalid or duplicate warehouse selection')
    if authorized_source_pairs is not None:
        pairs={(int(w),str(source)) for w,source in authorized_source_pairs}
        if any((b['warehouse_id'],b['platform']) not in pairs for b in batches):raise ValueError('Frozen source scope is no longer authorized')
    rows=None;seen=set()
    for source,inner in d['sources'].items():
        decoded=signing.loads(inner,salt='inventory-published-batches-v1',max_age=3600)
        ids=set(decoded['batches'])
        if ids & seen or not ids<=expected:raise ValueError('Invalid source selection')
        seen|=ids
        part=read_frozen(tenant_id=tenant_id,authorized_warehouse_ids=authorized,platform=source,token=inner,include_virtual=include_virtual,authorized_sku_ids=authorized_sku_ids,category_id=category_id)
        rows=part if rows is None else rows|part
    if seen!=expected:raise ValueError('Incomplete source selection')
    if rows is None:
        from .published_inventory_models import InventoryPublishedRow
        rows=InventoryPublishedRow.objects.none()
    return rows

def select_daily_warehouse_batches(*,tenant_id,warehouse_ids,platform,days,allowed_source_pairs=None):
    if len(days)>31:raise ValueError('At most 31 daily boundaries per call')
    return {day.isoformat():select_warehouse_batches(tenant_id=tenant_id,warehouse_ids=warehouse_ids,platform=platform,allowed_source_pairs=allowed_source_pairs,cutoff=datetime.combine(day+timedelta(days=1),time.min,tzinfo=utc.utc)-timedelta(microseconds=1)) for day in days}
