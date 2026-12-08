"""Frozen inventory core rollups; authorization is checked by each API caller."""
import hashlib,json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

VERSION='frozen-core-actor-multisource-v674'
QUANTITIES=('on_hand_qty','available_qty','reserved_qty','in_transit_qty','defective_qty','pending_putaway_qty')

def scope_key(*,tenant_id,platform,warehouse_ids,scope_fingerprint,category_id=None,include_virtual=False,start_date=None,end_date=None,site_code=None):
    if type(tenant_id) is not int or tenant_id<=0 or not platform: raise ValueError('Invalid scope')
    ids=sorted(set(warehouse_ids))
    if any(type(x) is not int or x<=0 for x in ids) or len(ids)>1000:raise ValueError('Invalid warehouses')
    if not isinstance(scope_fingerprint,str) or len(scope_fingerprint)!=64: raise ValueError('Fresh actor scope required')
    site_code=str(site_code or '').strip().upper() or None
    spec=dict(tenant_id=tenant_id,platform=platform,warehouse_ids=ids,actor_scope=scope_fingerprint,category_id=category_id,include_virtual=bool(include_virtual),start_date=start_date,end_date=end_date,site_code=site_code)
    return VERSION+':scope:'+hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest(),spec

def aggregate_frozen(rows):
    totals={k:Decimal(0) for k in QUANTITIES};unknown={k:0 for k in QUANTITIES}
    risks=dict(out=0,low=0,locked=0,unmapped=0);warehouses=defaultdict(lambda:dict(rows=0,on_hand=Decimal(0),available=Decimal(0),reserved=Decimal(0),in_transit=Decimal(0),known={k:0 for k in QUANTITIES},unknown={k:0 for k in QUANTITIES}))
    count=0;batches=set();refreshed=None;focus=[];focus_total=0;mapping_rows=0;mapping_known=0
    for row in rows:
        x=row.payload;count+=1;batches.add(row.batch_id);w=warehouses[x['warehouse_id']];w['rows']+=1
        known=set(x.get('provided_quantity_fields') or [])
        for k in QUANTITIES:
            if k in known and x.get(k) is not None:
                value=Decimal(str(x[k]));totals[k]+=value;w['known'][k]+=1
                short=k.removesuffix('_qty')
                if short in w:w[short]+=value
            else:unknown[k]+=1;w['unknown'][k]+=1
        a=Decimal(str(x['available_qty'])) if 'available_qty' in known and x.get('available_qty') is not None else None
        r=Decimal(str(x['reserved_qty'])) if 'reserved_qty' in known and x.get('reserved_qty') is not None else None
        hand=Decimal(str(x['on_hand_qty'])) if 'on_hand_qty' in known and x.get('on_hand_qty') is not None else None
        if hand is not None and hand>0:
            mapping_rows+=1;mapping_known+=int(row.internal_sku_id is not None)
        risks['out']+=int(hand is not None and hand>0 and a is not None and a<=0)
        risks['low']+=int(hand is not None and hand>0 and a is not None and r is not None and 0<a<=5 and r<=a)
        risks['locked']+=int(a is not None and r is not None and a>0 and r>a)
        risks['unmapped']+=int(row.internal_sku_id is None and 'on_hand_qty' in known and x.get('on_hand_qty') is not None and Decimal(str(x['on_hand_qty']))>0)
        meaningful=hand is not None and hand>0
        if a is not None and a != 0 and ((meaningful and (row.internal_sku_id is None or (a is not None and (a<=0 or (r is not None and ((0<a<=5) or r>a)))))) or (hand is not None and hand<0)):
            focus_total+=1
            focus.append(dict(pk=x.get('source_snapshot_id'),site_code=x.get('site_code'),warehouse_id=x['warehouse_id'],source_sku=x.get('source_sku'),internal_sku_id=row.internal_sku_id,available_qty=x.get('available_qty') if a is not None else None,reserved_qty=x.get('reserved_qty') if r is not None else None,on_hand_qty=x.get('on_hand_qty') if 'on_hand_qty' in known else None))
        stamp=x.get('snapshot_at_utc')
        if stamp and (refreshed is None or stamp>refreshed):refreshed=stamp
    return dict(totals={k.removesuffix('_qty'):(str(v) if count>unknown[k] else None) for k,v in totals.items()},risk_counts=risks,
        warehouses=[dict(warehouse_id=k,**{n:(str(v) if value['known'].get(n+'_qty',0)>0 else None) if isinstance(v,Decimal) else v for n,v in value.items()},quantity_status={q.removesuffix('_qty'):('unknown' if value['known'][q]==0 else 'partial' if value['unknown'][q] else 'complete') for q in QUANTITIES}) for k,value in sorted(warehouses.items())],
        snapshot=dict(row_count=count,refreshed_at=refreshed),mapping_coverage=dict(known_sku_count=mapping_known,sku_count=mapping_rows,ratio=mapping_known/mapping_rows if mapping_rows else None,basis='positive_on_hand'),
        data_quality=dict(unknown_quantity_rows=unknown,unmapped_sku_count=risks['unmapped']),
        focus=sorted(focus,key=lambda x:(x['available_qty'] is None,Decimal(str(x['available_qty'] or 0)),str(x['pk'])))[:20],focus_total=focus_total,selected_batch_ids=sorted(batches),risk_basis='quantity thresholds; not formal decision warnings')

def _fresh_core_actor(tenant_id, actor_id, expected_fingerprint):
    from types import SimpleNamespace
    from .inventory_dashboard_access import resolve_inventory_access
    if type(actor_id) is not int or actor_id <= 0:
        raise ValueError('Real actor identity required')
    actor, actual = resolve_inventory_access(SimpleNamespace(pk=actor_id, tenant_id=tenant_id))
    if actual != expected_fingerprint:
        raise ValueError('Actor data scope changed')
    return actor


def build_core(*,cache,tenant_id,platform,warehouse_ids,scope_fingerprint,category_id=None,include_virtual=False,start_date=None,end_date=None,actor_id=None,site_code=None):
    from django.utils import timezone
    from apps.commerce.inventory_warehouse_sources import select_warehouse_batches as select_batches,read_warehouse_frozen as read_frozen
    actor = _fresh_core_actor(tenant_id, actor_id, scope_fingerprint)
    from .inventory_dashboard_access import visible_published_rows
    key,spec=scope_key(tenant_id=tenant_id,platform=platform,warehouse_ids=warehouse_ids,scope_fingerprint=scope_fingerprint,category_id=category_id,include_virtual=include_virtual,start_date=start_date,end_date=end_date,site_code=site_code)
    if not cache.add(key+':lock',True,timeout=120):return dict(status='processing',retry_after=2)
    try:
        from apps.commerce.published_inventory_models import InventoryPublishedRow
        allowed_pairs=_source_pairs_for_actor(actor,InventoryPublishedRow.objects.filter(batch__tenant_id=tenant_id),spec['warehouse_ids'])
        chosen=select_batches(tenant_id=tenant_id,warehouse_ids=spec['warehouse_ids'],platform=platform,allowed_source_pairs=allowed_pairs)
        rows=read_frozen(tenant_id=tenant_id,authorized_warehouse_ids=spec['warehouse_ids'],platform=platform,token=chosen['token'],category_id=category_id,include_virtual=include_virtual)
        rows = visible_published_rows(actor, rows)
        if spec['site_code']: rows = rows.filter(payload__site_code__iexact=spec['site_code'])
        facts=list(rows.iterator(chunk_size=500))
        data=aggregate_frozen(facts)
        data["snapshot"].update(missing_warehouse_ids=chosen["missing_warehouse_ids"],partial=bool(chosen["missing_warehouse_ids"]))
        # Public batch identities come from actor-visible facts. The complete
        # selection remains private for the supersession check below.
        data['cost']=frozen_costs(tenant_id,facts)
        option_rows=read_frozen(tenant_id=tenant_id,authorized_warehouse_ids=spec['warehouse_ids'],platform=platform,token=chosen['token'],category_id=None,include_virtual=True)
        option_rows = visible_published_rows(actor, option_rows)
        if spec['site_code']: option_rows = option_rows.filter(payload__site_code__iexact=spec['site_code'])
        option_skus=set(option_rows.values_list('internal_sku_id',flat=True))
        enrich_core(data,spec,chosen,facts,actor_id=actor_id,option_skus=option_skus)
        now=timezone.now();fingerprint=hashlib.sha256(json.dumps(data['selected_batch_ids']).encode()).hexdigest()
        result_hash=hashlib.sha256(json.dumps(_stable_identity(data),sort_keys=True,default=str).encode()).hexdigest()
        result_key=key+':batches:'+fingerprint+':result:'+result_hash
        entry=dict(data=data,generated_at=now.isoformat(),stale_after=(now+timedelta(seconds=300)).isoformat(),scope=spec,scope_fingerprint=scope_fingerprint,batch_fingerprint=fingerprint,source='published_inventory_batches')
        latest_selection=select_batches(tenant_id=tenant_id,warehouse_ids=spec['warehouse_ids'],platform=platform,allowed_source_pairs=allowed_pairs)
        if sorted(latest_selection['selected_batch_ids'])!=sorted(chosen['selected_batch_ids']):return dict(status='superseded',selected_batch_ids=data['selected_batch_ids'])
        # Publish a complete immutable result before switching the scope pointer.
        _fresh_core_actor(tenant_id, actor_id, scope_fingerprint)
        cache.set(result_key,entry,timeout=86400)
        cache.set(key,dict(result_key=result_key),timeout=86400)
        cache.set(key+':status',dict(status='ready'),timeout=600)
        return dict(status='ready',result_key=result_key,selected_batch_ids=data['selected_batch_ids'])
    except Exception:
        # Last good result remains available; never publish a partial replacement.
        cache.set(key+':status',dict(status='failed'),timeout=600)
        raise
    # Lock expires without deletion: a late builder cannot delete a newer lease.

def read_core(*,cache,tenant_id,platform,warehouse_ids,scope_fingerprint,category_id=None,include_virtual=False,start_date=None,end_date=None,result_id=None,actor_id=None,site_code=None):
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime
    _fresh_core_actor(tenant_id, actor_id, scope_fingerprint)
    key,expected_scope=scope_key(tenant_id=tenant_id,platform=platform,warehouse_ids=warehouse_ids,scope_fingerprint=scope_fingerprint,category_id=category_id,include_virtual=include_virtual,start_date=start_date,end_date=end_date,site_code=site_code)
    if result_id is not None and (not isinstance(result_id,str) or not result_id.startswith(key+':batches:') or len(result_id)>512):raise ValueError('Invalid result generation')
    try:
        pointer={'result_key':result_id} if result_id else cache.get(key);entry=cache.get(pointer['result_key']) if pointer else None
        if entry is not None and (entry.get('scope')!=expected_scope or entry.get('scope_fingerprint')!=scope_fingerprint):raise ValueError('Result scope mismatch')
        state=cache.get(key+':status') or {}
    except Exception:return dict(processing=True,retry_after=2,precompute=dict(status='unavailable'))
    if not entry:return dict(processing=True,retry_after=2,precompute=dict(status=state.get('status','missing'),missing_warehouse_ids=state.get('missing_warehouse_ids',[])))
    stale=parse_datetime(entry['stale_after'])<=timezone.now() or state.get('status') in ('failed','incomplete')
    return dict(**entry['data'],precompute=dict(source=entry['source'],generated_at=entry['generated_at'],stale_after=entry['stale_after'],stale=stale,batch_fingerprint=entry['batch_fingerprint'],result_id=pointer['result_key'],build_status=state.get('status','ready')))


def frozen_costs(tenant_id,rows):
    from .inventory_cost_estimates import value_frozen_inventory
    return value_frozen_inventory(tenant_id, rows)


def enrich_core(data,spec,selection,facts,actor_id=None,option_skus=None):
    """Dimension metadata has no permission broadening and never reads raw quantities."""
    from apps.masterdata.models import WarehouseMaster
    from apps.products.models import ProductSKU
    actor = _fresh_core_actor(spec['tenant_id'], actor_id, spec['actor_scope'])
    from .inventory_dashboard_access import visible_inventory_snapshots
    visible = visible_inventory_snapshots(actor).order_by().values('warehouse_id')
    warehouse_metadata = WarehouseMaster.objects.filter(tenant_id=spec['tenant_id'], pk__in=spec['warehouse_ids']).filter(pk__in=visible)
    if spec.get('site_code'):
        warehouse_metadata = warehouse_metadata.filter(country_code__iexact=spec['site_code'])
    warehouse_map = {w.pk: w for w in warehouse_metadata}
    stocked={}
    for row in facts:
        payload=row.payload;warehouse=warehouse_map.get(payload['warehouse_id']);country=warehouse.country_code if warehouse else payload.get('site_code')
        if row.internal_sku_id and 'available_qty' in (payload.get('provided_quantity_fields') or []) and payload.get('available_qty') is not None and Decimal(str(payload['available_qty']))>0:
            stocked.setdefault(country,set()).add(row.internal_sku_id)
    data['stocked_sku_ids_by_country']={key:sorted(values) for key,values in stocked.items()}
    for w in data['warehouses']:
        item=warehouse_map.get(w['warehouse_id']);w.update(warehouse__name=item.name if item else '',warehouse__code=item.code if item else '',warehouse_type=item.warehouse_type if item else None,warehouse_status=item.status if item else None,country_code=item.country_code if item else None,sku_count=w.pop('rows'))
    for w in data['cost']['by_warehouse']:
        item=warehouse_map.get(w['warehouse_id']);w['warehouse_name']=item.name if item else ''
    data['options']=dict(countries=[dict(code=c,name=c) for c in sorted({w.country_code for w in warehouse_map.values() if w.country_code})],warehouses=[dict(id=w.pk,name=w.name,code=w.code,warehouse_type=w.warehouse_type,country_code=w.country_code,status=w.status) for w in sorted(warehouse_map.values(),key=lambda w:(w.code,w.pk))],categories=list(ProductSKU.objects.filter(tenant_id=spec['tenant_id'],pk__in=option_skus if option_skus is not None else {r.internal_sku_id for r in facts if r.internal_sku_id}).exclude(spu__category_node__isnull=True).order_by().values('spu__category_node_id','spu__category_node__name').distinct()))
    data['options']['categories']=[{'internal_sku__'+k:v for k,v in row.items()} for row in data['options']['categories']]
    sku_ids={r.internal_sku_id for r in facts if r.internal_sku_id}
    sku_meta={r['pk']:r for r in ProductSKU.objects.filter(tenant_id=spec['tenant_id'],pk__in=sku_ids).values('pk','sku_code','product_name','image_url','spu__spu_code','spu__legacy_spu_code','spu_id')}
    for row in data['focus']+data['cost'].get('unpriced_detail',{}).get('rows',[]):
        wh=warehouse_map.get(row['warehouse_id']);sku=sku_meta.get(row.get('internal_sku_id'),{})
        row.update(warehouse_name=wh.name if wh else '',internal_sku=sku.get('sku_code',''),spu_code=sku.get('spu__spu_code',''),legacy_spu_code=sku.get('spu__legacy_spu_code',''),product_name=sku.get('product_name',''),image_url=sku.get('image_url',''))
    data['filters']=dict(site_code=dict(supported=True),warehouse_id=dict(supported=True),category_id=dict(supported=True,value=spec['category_id']),include_virtual=dict(supported=True,value='true' if spec['include_virtual'] else 'false'))
    data.update(alerts=dict(status='unavailable',items=[],reason='formal warning snapshot not configured'),replenishment=dict(status='unavailable',items=[],reason='formal replenishment snapshot not configured'),trend=[],movement_trend=dict(status='unavailable',reason='movement enrichment not configured'),drilldown=dict(status='unavailable',reason='formal snapshot not configured'))
    data['trend']=frozen_daily_trend(spec, actor_id=actor_id)
    data['quality']=dict(warehouse_states=selection['warehouse_states'],unknown_quantity_rows=data['data_quality']['unknown_quantity_rows'])
    from types import SimpleNamespace
    from django.utils.dateparse import parse_datetime
    from .inventory_lot_age import lot_age_for
    age_rows=[{**r.payload,'snapshot_at_utc':parse_datetime(r.payload['snapshot_at_utc'])} for r in facts]
    data['lot_age']=lot_age_for(SimpleNamespace(tenant_id=spec['tenant_id']),{},age_rows)

    from django.conf import settings
    from django.contrib.auth import get_user_model
    from types import SimpleNamespace
    actor = _fresh_core_actor(spec['tenant_id'], actor_id, spec['actor_scope'])
    if actor is not None:
        from apps.permissions.services import get_user_permission_codes
        from apps.permissions.models import Permission
        if not actor.is_superuser and 'menu.sales_management.inventory_workbench.view' not in get_user_permission_codes(actor,Permission.PermissionType.MENU):
            actor=None
    if actor is not None:
        from .inventory_dashboard_precompute_enrichment import _country_sections,_movements
        countries={str(r.payload.get('site_code') or '').strip().upper() or '<unknown>' for r in facts}
        if not countries:countries={str(w.country_code).strip().upper() for w in warehouse_map.values() if w.country_code}
        params=dict(include_virtual='true' if spec['include_virtual'] else 'false',warehouse_ids=spec['warehouse_ids'])
        if spec.get('site_code'):params['site_code']=spec['site_code']
        elif len(countries)==1:params['site_code']=next(iter(countries))
        if len(spec['warehouse_ids'])==1:params['warehouse_id']=spec['warehouse_ids'][0]
        if spec['category_id']:params['category_id']=spec['category_id']
        for key in ('start_date','end_date'):
            if spec.get(key):params[key]=spec[key]
        request=SimpleNamespace(user=actor,query_params=params)
        params['country']=params.get('site_code')
        params['category']=params.get('category_id') or spec.get('category_id')
        from .inventory_capital_summary import publish_transit_summary,estimated_age_from_report
        data['capital_metrics']={}
        try:
            if not getattr(actor,'is_superuser',False):raise ValueError('Restricted allocation projection not proven')
            from .inventory_sailed_transit import build_sailed_transit
            from .inventory_cost_estimates import resolve_unit_costs
            data['capital_metrics']['transit']=build_sailed_transit(request.user,params,resolve_costs=resolve_unit_costs)
        except Exception:
            data['capital_metrics']['transit']={'status':'unavailable','reason':'summary_refresh_failed'}
        try:
            if not getattr(actor,'is_superuser',False):raise ValueError('Restricted allocation projection not proven')
            data['capital_metrics']['estimated_age']=estimated_age_from_report(request.user,params,{key for key,qty in _pair_quantities(facts).items() if qty is None or qty>0},current_quantities=_pair_quantities(facts))
        except Exception:
            data['capital_metrics']['estimated_age']={'status':'unknown','reason':'cached_report_unavailable'}
        alert_items=[];replenishment_items=[]
        for country in sorted(countries):
            country_request=SimpleNamespace(user=request.user,query_params={**params,'site_code':country})
            alerts,replenishment=_country_sections(country_request)
            matching_alerts=[a for a in alerts if str(a.get('country_code','')).upper()==country]
            matching_replenishment=[a for a in replenishment if str(a.get('country_code','')).upper()==country]
            unavailable=dict(country_code=country,status='unavailable',scope='country',reason='No formal snapshot for frozen inventory country')
            alert_items.extend(matching_alerts or [unavailable.copy()])
            replenishment_items.extend(matching_replenishment or [unavailable.copy()])
        image_ids={row.get('spu_id') for item in alert_items for row in item.get('results',[]) if row.get('spu_id')}
        images={}
        Spu=ProductSKU._meta.get_field('spu').related_model
        legacy_spu_codes=dict(Spu.objects.filter(tenant_id=spec['tenant_id'],pk__in=image_ids).values_list('pk','legacy_spu_code'))
        for sid,url in ProductSKU.objects.filter(tenant_id=spec['tenant_id'],spu_id__in=image_ids).exclude(image_url__isnull=True).exclude(image_url='').order_by('pk').values_list('spu_id','image_url'):
            images.setdefault(sid,url)
        for item in alert_items:
            for row in item.get('results',[]):
                row['image_url']=images.get(row.get('spu_id'),'')
                row['legacy_spu_code']=legacy_spu_codes.get(row.get('spu_id')) or ''
        from .inventory_spu_business import attach_spu_business
        attach_spu_business(request.user,alert_items,replenishment_items)
        data['data_quality']['formal_country_codes']=sorted(countries)
        data['alerts']=dict(status=_formal_status(alert_items),scope='country',items=alert_items,updated_at=max((a.get('updated_at') for a in alert_items if a.get('updated_at')),default=None))
        data['replenishment']=dict(status=_formal_status(replenishment_items),scope='country',items=replenishment_items)
        # Country-level formal decisions are never allocated to warehouses/categories.
        data['movement_trend']=_movements(request)


def frozen_daily_trend(spec, *, actor_id):
    actor = _fresh_core_actor(spec['tenant_id'], actor_id, spec['actor_scope'])
    from .inventory_dashboard_access import visible_published_rows
    from datetime import timezone as utc
    from django.db.models.functions import TruncDate
    from apps.commerce.published_inventory_models import InventoryPublishedBatch, InventoryPublishedRow
    from apps.commerce.inventory_warehouse_sources import select_daily_warehouse_batches as select_daily_batches,read_warehouse_frozen as read_frozen
    visible_rows=visible_published_rows(actor,InventoryPublishedRow.objects.all())
    if spec.get('site_code'): visible_rows=visible_rows.filter(payload__site_code__iexact=spec['site_code'])
    days=list(InventoryPublishedBatch.objects.filter(tenant_id=spec['tenant_id'],warehouse_id__in=spec['warehouse_ids'],published=True,pk__in=visible_rows.order_by().values('batch_id')).annotate(day=TruncDate('completed_at',tzinfo=utc.utc)).order_by('-day').values_list('day',flat=True).distinct()[:14])
    pairs=_source_pairs_for_actor(actor,visible_rows,spec['warehouse_ids'])
    selected=select_daily_batches(tenant_id=spec['tenant_id'],warehouse_ids=spec['warehouse_ids'],platform=spec['platform'],days=days,allowed_source_pairs=pairs)
    result=[]
    for day,selection in sorted(selected.items()):
        if selection['missing_warehouse_ids']:
            result.append(dict(date=day,status='incomplete',on_hand=None,available=None,reserved=None,missing_warehouse_ids=selection['missing_warehouse_ids']));continue
        rows=read_frozen(tenant_id=spec['tenant_id'],authorized_warehouse_ids=spec['warehouse_ids'],platform=spec['platform'],token=selection['token'],include_virtual=spec['include_virtual'],category_id=spec['category_id'])
        rows = visible_published_rows(actor, rows)
        if spec.get('site_code'): rows = rows.filter(payload__site_code__iexact=spec['site_code'])
        item=aggregate_frozen(rows.iterator(chunk_size=500))
        if not item['snapshot']['row_count']: continue
        result.append(dict(date=day,status='available',**{k:item['totals'][k] for k in ('on_hand','available','reserved')},unknown_quantity_rows=item['data_quality']['unknown_quantity_rows']))
    return result


def read_core_section(*,section,**kwargs):
    """Slice one stored generation; pass result_id from the first section to freeze it."""
    fields={'summary':('totals','cost','risk_counts','alerts','replenishment','mapping_coverage','snapshot','data_quality','quality','options','selected_batch_ids','filters','focus','focus_total','capital_metrics'), 'warehouses':('warehouses','cost'), 'trend':('trend','movement_trend'), 'age':('lot_age','capital_metrics'), 'cost_gaps':('cost',)}
    if section not in fields:raise ValueError('Unknown inventory result section')
    page=int(kwargs.pop('page',1));page_size=int(kwargs.pop('page_size',20))
    if page<1 or not 1<=page_size<=50:raise ValueError('Invalid detail pagination')
    result=read_core(**kwargs)
    if result.get('processing'):return result
    if section=='cost_gaps':
        details=result.get('cost',{}).get('unpriced_detail',{})
        return {'cost_gaps':{**details,'rows':details.get('rows',[])[(page-1)*page_size:page*page_size],'page':page,'page_size':page_size},'precompute':result['precompute'],'selected_batch_ids':result['selected_batch_ids']}
    result=dict(result)
    if 'cost' in result:
        result['cost']={**result['cost'],'unpriced_detail':{k:v for k,v in result['cost'].get('unpriced_detail',{}).items() if k!='rows'}}
    return {**{key:result[key] for key in fields[section] if key in result},'selected_batch_ids':result['selected_batch_ids'],'precompute':result['precompute']}


def _formal_status(items):
    if items and all(x.get('status')=='available' for x in items):return 'available'
    return 'partial' if any(x.get('status') in {'available','partial'} for x in items) else 'unavailable'


def _pair_quantities(facts):
    values={}
    for row in facts:
        if not row.internal_sku_id:continue
        key=(row.payload['warehouse_id'],row.internal_sku_id)
        qty=row.payload.get('on_hand_qty') if 'on_hand_qty' in (row.payload.get('provided_quantity_fields') or []) else None
        if key not in values:values[key]=Decimal(str(qty)) if qty is not None else None
        elif values[key] is not None:values[key]=values[key]+Decimal(str(qty)) if qty is not None else None
    return values


def _stable_identity(value):
    if isinstance(value,dict):return {k:_stable_identity(v) for k,v in value.items() if k not in {'calculated_at','updated_at','generated_at','cache_hit'}}
    if isinstance(value,list):return [_stable_identity(v) for v in value]
    return value


def _dashboard_cache_for_blocks():
    from .inventory_dashboard_precompute_enrichment import _dashboard_cache
    return _dashboard_cache()


def _source_pairs_for_actor(actor, rows, warehouse_ids):
    from apps.permissions.models import DataScope
    from apps.permissions.services import get_permission_data_scopes
    grants=get_permission_data_scopes(actor,'sales_management.view',resource_code='commerce.inventory')
    if actor.is_superuser or any(g.get('scope_type')==DataScope.ScopeType.ALL for g in grants):return None
    from .inventory_dashboard_access import visible_published_rows
    return list(visible_published_rows(actor,rows.filter(batch__warehouse_id__in=warehouse_ids)).order_by().values_list('batch__warehouse_id','batch__platform').distinct())
