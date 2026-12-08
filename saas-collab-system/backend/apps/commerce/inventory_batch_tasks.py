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
    attempt.status='success';attempt.save(update_fields=['status'])
    rollup=queue_default_rollup(tenant_id,batch.platform)
    return {'status':'published','batch_id':batch.pk,'rollup':rollup}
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
    rollup=queue_default_rollup(tenant_id,platform or 'jifeng_wms',only_if_stale=True)
    return {'rollup':rollup,'status':'scanned','jobs':len(jobs),'queued_run_ids':queued,'next_after_job_id':next_cursor,'wrapped':not bool(jobs),'warehouse_scope':'actual run warehouse IDs; no hardcoded warehouse list'}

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


def _default_rollup_scope(tenant_id,platform):
    """Same active multi-source scope as the workbench; no raw inventory scan."""
    from apps.sales_management.inventory_dashboard_precomputed_api import resolve_scope,configured_warehouses
    from apps.sales_management.inventory_dashboard_access import resolve_inventory_access
    from types import SimpleNamespace
    configured=getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_ACTOR_IDS',{})
    actor_id=configured.get(str(tenant_id),configured.get(tenant_id))
    if type(actor_id) is not int:raise ValueError('No approved rollup actor')
    actor,fingerprint=resolve_inventory_access(SimpleNamespace(pk=actor_id,tenant_id=tenant_id))
    spec=resolve_scope(tenant_id,{},configured_warehouses(tenant_id,actor))
    spec.update(actor_id=actor.pk,scope_fingerprint=fingerprint)
    if len(spec['warehouse_ids'])>1000:raise ValueError('Default rollup scope exceeds bounded warehouses')
    return spec


def _queue_default_rollup(tenant_id,platform,only_if_stale=False):
    """Queue only after commit; broker/cache failures do not undo source publication."""
    from django.db import transaction
    if not getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_ENABLED',False):return 'disabled'
    if tenant_id not in getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_TENANT_IDS',[]):return 'tenant_scope_denied'
    spec=_default_rollup_scope(tenant_id,platform)
    if not spec['warehouse_ids']:return 'source_not_configured'
    from apps.sales_management.inventory_dashboard_precompute import scope_key,read_core
    from apps.sales_management.inventory_dashboard_precompute_enrichment import _dashboard_cache
    from apps.sales_management.inventory_dashboard_precompute_tasks import build_inventory_dashboard_core
    cache=_dashboard_cache();key,_=scope_key(**{k:v for k,v in spec.items() if k!='actor_id'})
    if only_if_stale:
        data=read_core(cache=cache,**spec)
        from datetime import timedelta
        from django.utils import timezone
        from django.utils.dateparse import parse_datetime
        state=data.get('precompute',{})
        expiry=parse_datetime(state.get('stale_after') or '')
        near_expiry=bool(expiry and not timezone.is_naive(expiry) and expiry<=timezone.now()+timedelta(seconds=30))
        if not data.get('processing') and not state.get('stale') and not near_expiry:return 'fresh'
    def dispatch():
        try:
            if not cache.add(key+':dispatch',True,timeout=15):return
            build_inventory_dashboard_core.apply_async(kwargs=spec,queue=getattr(settings,'INVENTORY_PUBLIC_BATCH_QUEUE','public-inventory-batches'))
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Default inventory rollup dispatch failed; compensation will retry')
    transaction.on_commit(dispatch,robust=True)
    return 'scheduled_after_commit'


def queue_default_rollup(tenant_id,platform,only_if_stale=False):
    try:return _queue_default_rollup(tenant_id,platform,only_if_stale=only_if_stale)
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Inventory rollup enqueue unavailable; published source preserved')
        return 'queue_unavailable'
