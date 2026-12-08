"""Optional immutable stock facts for the category/SPU inventory menu."""
import hashlib,json
from django.conf import settings
from django.db.models import F,OuterRef,Subquery,CharField,Q
from django.db.models.functions import Cast
from django.db.models.fields.json import KeyTextTransform
from rest_framework.exceptions import ValidationError


def facts(actor,country,permissions,token=None,query_scope=None):
    if country.tenant_id!=actor.tenant_id:raise ValidationError({'country_id':'国家不属于当前租户。'})
    def legacy(reason):
        if token:raise ValidationError({'inventory_token':'固定批次不可回退，请重新查询。'})
        return None,dict(source='legacy',reason=reason,mixed_sources=False)
    enabled=getattr(settings,'INVENTORY_CATEGORY_PUBLIC_READ_ENABLED',False)
    tenants=getattr(settings,'INVENTORY_CATEGORY_PUBLIC_TENANT_IDS',[])
    if not enabled or actor.tenant_id not in tenants:
        return legacy('public_reader_disabled')
    from apps.commerce import country_decisions as domain
    from apps.commerce.inventory_warehouse_sources import select_warehouse_batches,read_warehouse_frozen
    from apps.commerce.published_inventory_models import InventoryPublishedBatch as Batch
    from apps.masterdata.models import WarehouseMaster
    from apps.products.models import ProductSKU
    from .scopes import filter_inventory_queryset
    audit=getattr(settings,'INVENTORY_CATEGORY_PUBLIC_SOURCE_AUDITS',{}).get(str(actor.tenant_id))
    if not isinstance(audit,dict):return legacy('source_scope_not_audited')
    published=Batch.objects.filter(tenant_id=actor.tenant_id,published=True,warehouse_id__in=WarehouseMaster.objects.filter(tenant_id=actor.tenant_id).values('pk'))
    providers=set(published.values_list('platform',flat=True).distinct())
    branches=domain._inventory_branches(actor,permissions,include_best=False,source_providers=providers)
    # Enabled warehouses form the menu scope. A warehouse without a published
    # batch remains an explicit missing source in metadata, never a zero row.
    whs=list(WarehouseMaster.objects.filter(tenant_id=actor.tenant_id,country_code__iexact=country.country_code))
    whs=[w for w in whs if any(b.allows_source(w.pk,provider,country.country_code) for b in branches for provider in providers)]
    ids=[w.pk for w in whs]
    allowed_pairs={(w.pk,provider) for w in whs for branch in branches for provider in branch.providers if branch.allows_source(w.pk,provider,country.country_code)}
    from django.core import signing
    scope=query_scope or {}
    signature=domain.permission_signature(actor,permissions)
    if token:
        try:
            bound=signing.loads(token,salt='category-inventory-selection-v1',max_age=3600)
            if bound['scope']!=scope or bound['permission']!=signature:raise ValueError()
            pinned=signing.loads(bound['batch_token'],salt='inventory-workbench-multi-source-v1',max_age=3600)
            if pinned['tenant']!=actor.tenant_id or not set(pinned['warehouses'])<=set(ids):raise ValueError()
            pinned_batches=list(Batch.objects.filter(tenant_id=actor.tenant_id,pk__in=pinned['batches']).values('pk','warehouse_id','platform'))
            selection={'token':bound['batch_token'],'warehouse_sources':{r['warehouse_id']:r['platform'] for r in pinned_batches},'selected_batch_ids':sorted(pinned['batches']),'missing_warehouse_ids':sorted(set(ids)-{r['warehouse_id'] for r in pinned_batches})}
        except (ValueError,KeyError,TypeError,signing.BadSignature) as exc:raise ValidationError({'inventory_token':'筛选或授权范围已改变，请重新查询。'}) from exc
    else:
        selection=select_warehouse_batches(tenant_id=actor.tenant_id,platform='warehouse_sources_v1',warehouse_ids=ids,allowed_source_pairs=allowed_pairs)
    try:rows=read_warehouse_frozen(tenant_id=actor.tenant_id,platform='warehouse_sources_v1',authorized_warehouse_ids=ids,token=selection['token'],authorized_source_pairs=allowed_pairs)
    except (ValueError,signing.BadSignature) as exc:
        # A pinned selection must never silently switch to raw or another batch.
        raise ValidationError({'inventory_token':'批次选择已失效或范围不一致，请重新查询。'}) from exc
    product=ProductSKU.objects.filter(tenant_id=actor.tenant_id,pk=OuterRef('internal_sku_id')).values('spu_id')[:1]
    rows=rows.annotate(warehouse_id=F('batch__warehouse_id'),site_code=Cast(KeyTextTransform('site_code','payload'),CharField()),**{'internal_sku__spu_id':Subquery(product),'source_run__sync_job__integration_config__platform':F('batch__platform')})
    rows=filter_inventory_queryset(actor,domain.INVENTORY,rows,permission_cache=permissions)
    mapped=domain.skus_for(actor,country,permissions).values('pk')
    unmapped=Q(pk__in=[])
    for branch in branches:
        if not branch.product_restricted:
            for provider in providers & branch.providers:
                source_query=branch.source_filter()
                unmapped |= (source_query if source_query else Q(pk__isnull=False)) & Q(batch__platform=provider)
    rows=rows.filter(Q(internal_sku_id__in=mapped)|(Q(internal_sku_id__isnull=True)&unmapped)).select_related('batch__source_run')
    names={w.pk:w.name for w in whs};result=[]
    for row in rows:
        payload=row.payload
        result.append(dict(id=payload['source_snapshot_id'],site_code=payload['site_code'],internal_sku_id=row.internal_sku_id,source_sku=row.source_sku,seller_sku=payload.get('seller_sku'),warehouse_id=row.batch.warehouse_id,**{'warehouse__name':names[row.batch.warehouse_id]},on_hand_qty=payload.get('on_hand_qty'),available_qty=payload.get('available_qty'),provided_quantity_fields=payload.get('provided_quantity_fields',[]),source_run_id=row.batch.source_run_id,**{'source_run__status':row.batch.source_run.status,'source_run__failed_count':row.batch.source_run.failed_count}))
    from django.core import signing
    decoded=signing.loads(selection['token'],salt='inventory-workbench-multi-source-v1',max_age=3600)
    batches=sorted(decoded['batches'])
    identities=list(Batch.objects.filter(pk__in=batches,tenant_id=actor.tenant_id).order_by('pk').values_list('pk','content_hash'))
    generation=hashlib.sha256(json.dumps(identities).encode()).hexdigest()
    bound_token=signing.dumps({'batch_token':selection['token'],'scope':scope,'permission':signature},salt='category-inventory-selection-v1',compress=True)
    return result,dict(source='published_warehouse_batches',mixed_sources=True,platforms=sorted({source for _,source in allowed_pairs}),warehouse_sources=selection['warehouse_sources'],missing_warehouse_ids=selection['missing_warehouse_ids'],country_id=country.pk,selected_batch_ids=batches,inventory_token=bound_token,generation=generation)
