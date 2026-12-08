"""Immutable public inventory context for the inventory operations read API."""
from collections import defaultdict
from types import SimpleNamespace
from decimal import Decimal
from datetime import datetime
import hashlib,json,uuid
from dataclasses import asdict,is_dataclass
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db.models import F,Window
from django.db.models.functions import RowNumber,Cast
from django.db.models.fields.json import KeyTextTransform
from django.db.models import BigIntegerField
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError
from . import country_decisions as domain
from .inventory_batch_reading import select_batches,read_frozen
from .published_inventory_models import InventoryPublishedBatch as Batch,InventoryPublishedRow as Row
from apps.integrations.models import SyncJob
from apps.masterdata.models import WarehouseMaster
from apps.products.models import ProductSKU

SALT='operations-inventory-batches-v2-warehouse-source'
TTL=3300

def _warehouse_source_selection(pointers, warehouse_sets):
    """One authorized source per warehouse; retain BEST's published SKU partitions.

    A newer observation from another source supersedes the previous source as
    a whole, so the same warehouse stock is never added twice. BEST partitions
    remain a compatibility representation within that single selected source.
    """
    winners = {}
    for pointer in pointers:
        warehouse = pointer['warehouse_id']
        if warehouse not in warehouse_sets.get(pointer['platform'], ()):
            continue
        previous = winners.get(warehouse)
        if previous is None or (pointer['completed_at'], pointer['pk']) > (previous['completed_at'], previous['pk']):
            winners[warehouse] = pointer
    selected = {source: [warehouse for warehouse in warehouses
        if warehouse not in winners or winners[warehouse]['platform'] == source]
        for source, warehouses in warehouse_sets.items()}
    selected = {source: warehouses for source, warehouses in selected.items() if warehouses}
    captured = [pointer for pointer in pointers
        if pointer['warehouse_id'] in selected.get(pointer['platform'], ())]
    return selected, captured


def scope_for(actor,country,values,permissions):
    excluded={'offset','limit','read_projection','refresh','inventory_token'}
    query={k:sorted(v) if isinstance(v,set) else v for k,v in values.items() if k not in excluded}
    def normalize(x):
        if is_dataclass(x):return normalize(asdict(x))
        if isinstance(x,dict):return {str(k):normalize(v) for k,v in sorted(x.items(),key=lambda i:str(i[0]))}
        if isinstance(x,(set,frozenset)):return sorted((normalize(v) for v in x),key=str)
        if isinstance(x,(tuple,list)):return [normalize(v) for v in x]
        return x
    raw={'identity':normalize(domain._inventory_identity(actor,country)),'branches':normalize(domain._inventory_branches(actor,permissions,include_best=True,source_providers=domain._inventory_source_providers(actor,permissions))),'tenant':actor.tenant_id,'actor':actor.pk,'country':country.pk,'query':query,'permission':domain.permission_signature(actor,permissions),'source_scope':domain.inventory_source_scope_signature(actor,country.pk)}
    return hashlib.sha256(json.dumps(raw,sort_keys=True,default=str).encode()).hexdigest()

def _fallback(actor,country,permissions,scope,reason):
    context=domain.inventory_context_for(actor,country,include_best=True,permission_cache=permissions)
    key='inventory-operations-frozen-legacy:'+uuid.uuid4().hex
    # Trusted server-side cache: models/branches are never accepted from the caller.
    cache.set(key,context,timeout=TTL)
    bound={'scope':scope,'mode':'legacy_frozen','key':key}
    token=signing.dumps(bound,salt=SALT,compress=True)
    return context,{'source':'legacy_frozen','reason':reason,'mixed_sources':False,'inventory_token':token,'selected_batch_ids':[]}

def operations_inventory_context(actor,country,values,permissions,token=''):
    domain.require_metrics(actor,permissions)
    scope=scope_for(actor,country,values,permissions)
    bound=None
    if token:
        try:
            bound=signing.loads(token,salt=SALT,max_age=TTL)
            if bound.get('scope')!=scope:raise ValueError()
            if bound.get('mode')=='legacy_frozen':
                context=cache.get(bound['key'])
                if not context or context['identity']!=domain._inventory_identity(actor,country):raise ValueError()
                if context['branches']!=domain._inventory_branches(actor,permissions,include_best=True):raise ValueError()
                current=set(WarehouseMaster.objects.filter(tenant_id=actor.tenant_id,status='active',country_code__iexact=country.country_code,pk__in=context['warehouses']).values_list('pk',flat=True))
                if current!=set(context['warehouses']):raise ValueError()
                # Recheck current products before the API derives counts/categories.
                products=ProductSKU.objects.filter(tenant_id=actor.tenant_id,pk__in=context['by_sku'],is_active=True).exclude(inventory_type='virtual').select_related('spu__category_node').in_bulk()
                filtered=defaultdict(list)
                for sku_id,records in context['by_sku'].items():
                    sku=products.get(sku_id)
                    if sku is None:continue
                    for row in records:
                        if any(branch.allows_product(sku) and branch.allows_source(row.warehouse_id,row.inventory_provider,row.site_code) for branch in context['branches']):filtered[sku_id].append(row)
                context={**context,'by_sku':filtered}
                return context,{'source':'legacy_frozen','mixed_sources':False,'inventory_token':token,'selected_batch_ids':[]}
            if bound.get('mode')=='public_ref':
                bound=cache.get(bound['key'])
                if not bound or bound.get('scope')!=scope:raise ValueError()
            if bound.get('mode')!='public':raise ValueError()
        except (ValueError,KeyError,TypeError,signing.BadSignature) as exc:
            raise ValidationError({'inventory_token':'查询批次已失效或筛选、授权已变更，请重新查询。'}) from exc
    branches=domain._inventory_branches(actor,permissions,include_best=True,source_providers=domain._inventory_source_providers(actor,permissions))
    whs=list(WarehouseMaster.objects.filter(tenant_id=actor.tenant_id,country_code__iexact=country.country_code))
    providers={p for b in branches for p in b.providers}
    warehouse_sets={}
    unpublished_sources=0
    for provider in sorted(providers):
        eligible=[w for w in whs if any(provider in b.providers and b.allows_source(w.pk,provider,country.country_code) for b in branches)]
        if not eligible:continue
        jobs=SyncJob.objects.filter(tenant_id=actor.tenant_id,integration_config__tenant_id=actor.tenant_id,integration_config__platform=provider,resource_type='inventory_snapshot')
        published=Batch.objects.filter(tenant_id=actor.tenant_id,platform=provider,published=True)
        known=set(published.values_list('source_run__sync_job_id',flat=True))
        if jobs.filter(warehouse_authorization__isnull=True).exclude(pk__in=known).exists():
            unpublished_sources+=1
        pool=set(jobs.values_list('warehouse_authorization__warehouse_id',flat=True))|set(published.values_list('warehouse_id',flat=True));pool.discard(None)
        warehouse_sets[provider]=sorted(w.pk for w in eligible if w.pk in pool)
    now=timezone.now() if not bound else parse_datetime(bound['as_of'])
    if not now:raise ValidationError({'inventory_token':'查询时间无效。'})
    # Resolve sources before selection, under the actor's exact source branches.
    pointers=list(Batch.objects.filter(tenant_id=actor.tenant_id,platform__in=providers,warehouse_id__in={w for ids in warehouse_sets.values() for w in ids},published=True,completed_at__lte=now).values('pk','platform','warehouse_id','completed_at'))
    warehouse_sets,pointers=_warehouse_source_selection(pointers,warehouse_sets)
    # An unsynchronized source must not erase another warehouse's published facts.
    # Keep it unknown; only the all-legacy case uses the frozen legacy reader.
    missing_warehouses=sorted({w for source,ids in warehouse_sets.items() for w in ids if not any(p['warehouse_id']==w and p['platform']==source for p in pointers)})
    if not pointers:
        if bound:raise ValidationError({'inventory_token':'库存批次已失效，请重新查询。'})
        return _fallback(actor,country,permissions,scope,'no_complete_public_batch')
    warehouse_sets={source:[w for w in ids if any(p['warehouse_id']==w and p['platform']==source for p in pointers)] for source,ids in warehouse_sets.items()}
    warehouse_sets={source:ids for source,ids in warehouse_sets.items() if ids}
    if bound and bound.get('warehouses')!=warehouse_sets:raise ValidationError({'inventory_token':'仓库范围已变化，请重新查询。'})
    selections={}
    if not bound:
        ids=[item['pk'] for item in pointers]
        for provider,warehouses in warehouse_sets.items():
            if provider==domain.BEST:
                captured=[item for item in pointers if item['platform']==provider and item['warehouse_id'] in warehouses]
                missing=set(warehouses)-{item['warehouse_id'] for item in captured}
                if missing:return _fallback(actor,country,permissions,scope,'missing_complete_public_batch')
                selected=set(_best_latest(Row.objects.filter(batch_id__in=[item['pk'] for item in captured])).values_list('batch_id',flat=True))
                # Retain a warehouse pointer even for a successful empty observation.
                for wh in warehouses:
                    local=[item for item in captured if item['warehouse_id']==wh]
                    if not any(item['pk'] in selected for item in local):selected.add(max(local,key=lambda item:(item['completed_at'],item['pk']))['pk'])
                selections[provider]=signing.dumps({'tenant':actor.tenant_id,'platform':provider,'resource':'inventory_snapshot','warehouses':warehouses,'batches':sorted(selected)},salt='inventory-published-batches-v1')
            else:
                selection=select_batches(tenant_id=actor.tenant_id,warehouse_ids=warehouses,platform=provider,allowed_batch_ids=ids)
                if selection['missing_warehouse_ids']:return _fallback(actor,country,permissions,scope,'missing_complete_public_batch')
                selections[provider]=selection['token']
        bound={'scope':scope,'mode':'public','warehouses':warehouse_sets,'selections':selections,'as_of':now.isoformat()}
        token=signing.dumps(bound,salt=SALT,compress=True)
        if len(token)>12000:
            key='inventory-operations-public-manifest:'+uuid.uuid4().hex
            cache.set(key,bound,timeout=TTL)
            token=signing.dumps({'scope':scope,'mode':'public_ref','key':key},salt=SALT,compress=True)
    context={'source_scope':'warehouse_sources_v1','identity':domain._inventory_identity(actor,country),'branches':branches,'now':now,'by_sku':defaultdict(list),'warehouses':{w.pk:w for w in whs if any(w.pk in ids for ids in warehouse_sets.values())},'coverage':set(),'unmapped':set()}
    batch_ids=set()
    for provider,warehouse_ids in warehouse_sets.items():
        try:
            queryset=read_frozen(tenant_id=actor.tenant_id,authorized_warehouse_ids=warehouse_ids,platform=provider,token=bound['selections'][provider],include_virtual=provider==domain.BEST)
            if provider==domain.BEST:queryset=_best_latest(queryset)
            rows=list(queryset.select_related('batch__source_run'))
        except (ValueError,KeyError,signing.BadSignature) as exc:raise ValidationError({'inventory_token':'库存批次已失效，请重新查询。'}) from exc
        batch_ids.update(signing.loads(bound['selections'][provider],salt='inventory-published-batches-v1',max_age=3600)['batches'])
        skus=ProductSKU.objects.filter(tenant_id=actor.tenant_id,pk__in={row.internal_sku_id for row in rows if row.internal_sku_id}).select_related('spu__category_node').in_bulk()
        for row in rows:
            payload=row.payload;site=str(payload.get('site_code') or country.country_code);pair=(row.batch.warehouse_id,provider,site)
            permitted=[b for b in branches if provider in b.providers and b.allows_source(*pair)]
            if not permitted:continue
            batch_ids.add(row.batch_id)
            if any(not b.product_restricted for b in permitted):
                context['coverage'].add(pair)
                if row.internal_sku_id is None:context['unmapped'].add(pair)
            sku=skus.get(row.internal_sku_id)
            if not sku or sku.inventory_type=='virtual' or not any(b.allows_product(sku) for b in permitted):continue
            stamp=payload.get('snapshot_at_utc') or row.batch.completed_at.isoformat()
            record=SimpleNamespace(pk=payload['source_snapshot_id'],id=payload['source_snapshot_id'],internal_sku_id=sku.pk,warehouse_id=row.batch.warehouse_id,site_code=site,source_sku=row.source_sku,inventory_provider=provider,provided_quantity_fields=payload.get('provided_quantity_fields',[]),snapshot_at_utc=parse_datetime(stamp),source_run_id=row.batch.source_run_id,source_run=row.batch.source_run)
            for field in ('available_qty','on_hand_qty','in_transit_qty'):
                value=payload.get(field) if field in record.provided_quantity_fields else None;setattr(record,field,None if value is None else Decimal(str(value)))
            context['by_sku'][sku.pk].append(record)
        for warehouse_id in warehouse_ids:
            pair=(warehouse_id,provider,country.country_code.upper())
            if any(provider in b.providers and b.allows_source(*pair) for b in branches):context['coverage'].add(pair)
    return context,{'source':'published_warehouse_batches','mixed_sources':False,'missing_warehouse_ids':missing_warehouses,'unpublished_source_count':unpublished_sources,'inventory_token':token,'selected_batch_ids':sorted(batch_ids),'generation':hashlib.sha256(json.dumps(list(Batch.objects.filter(pk__in=batch_ids,tenant_id=actor.tenant_id).order_by('pk').values_list('pk','content_hash'))).encode()).hexdigest()}


def _best_latest(queryset):
    # BEST APIs may collect separate SKU partitions. Keep latest fact per source
    # identity across captured published partitions, not just the newest run.
    return queryset.annotate(_site=KeyTextTransform('site_code','payload'),_stamp=KeyTextTransform('snapshot_at_utc','payload'),_source_id=Cast(KeyTextTransform('source_snapshot_id','payload'),BigIntegerField())).annotate(_latest=Window(expression=RowNumber(),partition_by=[F('batch__warehouse_id'),F('_site'),F('source_sku')],order_by=[F('_stamp').desc(),F('_source_id').desc(),F('pk').desc()])).filter(_latest=1)
