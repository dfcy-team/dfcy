from celery import shared_task
from django.conf import settings
from .inventory_batch_reading import publish_complete_run
from .published_inventory_models import InventoryBatchBuildAttempt as Attempt
@shared_task(name='commerce.publish_verified_inventory_batch')
def publish_verified_inventory_batch(tenant_id,warehouse_id,run_id,expected_count=None,evidence_reference="",attempt_id=None):
    if not getattr(settings,'INVENTORY_PUBLIC_BATCH_BUILD_ENABLED',False):return {'status':'disabled'}
    allowed=getattr(settings,'INVENTORY_PUBLIC_BATCH_REPAIR_TENANT_IDS',[])
    if allowed and tenant_id not in allowed:return {'status':'tenant_scope_denied'}
    attempt=Attempt.objects.get(pk=attempt_id,tenant_id=tenant_id,warehouse_id=warehouse_id,source_run_id=run_id) if attempt_id else Attempt.objects.create(tenant_id=tenant_id,warehouse_id=warehouse_id,source_run_id=run_id,status='running')
    attempt.status='running';attempt.save(update_fields=['status'])
    try:
        batch=publish_complete_run(tenant_id=tenant_id,warehouse_id=warehouse_id,run_id=run_id,expected_count=expected_count,evidence_reference=evidence_reference)
    except Exception as exc:
        attempt.status='failed';attempt.error_code=type(exc).__name__;attempt.save(update_fields=['status','error_code'])
        return {'status':'failed','attempt_id':attempt.pk,'previous_published_preserved':True}
    attempt.status='success';attempt.save(update_fields=['status']);return {'status':'published','batch_id':batch.pk}
@shared_task(name='commerce.repair_verified_inventory_batches')
def repair_verified_inventory_batches(tenant_id=None,after_job_id=None,limit=20,platform=None):
    if not getattr(settings,'INVENTORY_PUBLIC_BATCH_REPAIR_ENABLED',False):return {'status':'disabled'}
    if type(limit) is not int or not 1<=limit<=100:raise ValueError('Invalid bounded compensation limit')
    if tenant_id is None:
        tenants=getattr(settings,'INVENTORY_PUBLIC_BATCH_REPAIR_TENANT_IDS',[])
        if not tenants:return {'status':'tenant_scope_required'}
        if len(tenants)>100:raise ValueError('Tenant dispatch exceeds bound')
        for tid in tenants:
            if type(tid) is not int or tid<1:raise ValueError('Invalid tenant scope')
            repair_verified_inventory_batches.delay(tenant_id=tid,limit=limit,platform=platform)
        return {'status':'tenant_scopes_queued','count':len(tenants)}
    if type(tenant_id) is not int or tenant_id<1:raise ValueError('Invalid tenant scope')
    allowed=getattr(settings,'INVENTORY_PUBLIC_BATCH_REPAIR_TENANT_IDS',[])
    if allowed and tenant_id not in allowed:return {'status':'tenant_scope_denied'}
    from django.core.cache import cache
    from apps.integrations.models import SyncJob
    key='public-inventory-batch-repair:v2:'+str(tenant_id)+':'+str(platform or 'all')
    if after_job_id is None:
        try:cursor=cache.get(key,0)
        except Exception:cursor=0
    else:cursor=after_job_id
    if type(cursor) is not int or cursor<0:raise ValueError('Invalid job checkpoint')
    jobs=SyncJob.objects.filter(tenant_id=tenant_id,integration_config__tenant_id=tenant_id,resource_type='inventory_snapshot',pk__gt=cursor)
    if platform:jobs=jobs.filter(integration_config__platform=platform)
    jobs=list(jobs.order_by('pk')[:limit]);queued=[]
    for job in jobs:
        run=job.runs.filter(tenant_id=tenant_id,status='success',finished_at__isnull=False).order_by('-finished_at','-pk').first()
        if run and enqueue_after_complete_run(run,only_missing=True):queued.append(run.pk)
    next_cursor=jobs[-1].pk if jobs else 0
    try:cache.set(key,next_cursor,timeout=604800)
    except Exception:pass
    return {'status':'scanned','jobs':len(jobs),'queued_run_ids':queued,'next_after_job_id':next_cursor,'wrapped':not bool(jobs),'warehouse_scope':'actual run warehouse IDs; no hardcoded warehouse list'}

def enqueue_after_complete_run(run,only_missing=False):
    from django.db import transaction
    if not getattr(settings,'INVENTORY_PUBLIC_BATCH_BUILD_ENABLED',False):return False
    if run.status!='success' or not run.finished_at or run.sync_job.resource_type!='inventory_snapshot':return False
    allowed=getattr(settings,'INVENTORY_PUBLIC_BATCH_REPAIR_TENANT_IDS',[])
    if allowed and run.tenant_id not in allowed:return False
    from .models import InventorySnapshot
    warehouse_ids=list(InventorySnapshot.objects.filter(tenant_id=run.tenant_id,source_run=run).order_by().values_list('warehouse_id',flat=True).distinct())
    log=run.masked_log if isinstance(run.masked_log,dict) else {}
    scope=log.get('inventory_warehouse_scope',{})
    if isinstance(scope,dict) and scope.get('version')=='internal-warehouse-master-v1':
        warehouse_ids=sorted(set(warehouse_ids)|{w for w in scope.get('warehouse_ids',[]) if type(w) is int and w>0})
    if len(warehouse_ids)>1000:raise ValueError('Warehouse dispatch exceeds bounded scope')
    if only_missing:
        from .published_inventory_models import InventoryPublishedBatch
        published=set(InventoryPublishedBatch.objects.filter(tenant_id=run.tenant_id,source_run_id=run.pk,published=True,warehouse_id__in=warehouse_ids,platform=run.sync_job.integration_config.platform).values_list('warehouse_id',flat=True))
        warehouse_ids=[w for w in warehouse_ids if w not in published]
    for warehouse_id in warehouse_ids:
        attempt=Attempt.objects.create(tenant_id=run.tenant_id,warehouse_id=warehouse_id,source_run_id=run.pk,status='queued')
        payload=dict(tenant_id=run.tenant_id,warehouse_id=warehouse_id,run_id=run.pk,attempt_id=attempt.pk)
        def dispatch(payload=payload,attempt_id=attempt.pk):
            try:publish_verified_inventory_batch.delay(**payload)
            except Exception as exc:Attempt.objects.filter(pk=attempt_id).update(status='failed',error_code='dispatch_'+type(exc).__name__)
        transaction.on_commit(dispatch,robust=True)
    return bool(warehouse_ids)
