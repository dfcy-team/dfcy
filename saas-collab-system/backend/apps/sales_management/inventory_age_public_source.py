"""Age menu source adapter; authorization remains the original menu policy."""
from datetime import datetime, timedelta, time
from collections import defaultdict
from django.conf import settings
from apps.products.models import ProductSKU
from apps.masterdata.models import WarehouseMaster

def _quantity_facts(raw):
    provided=set(raw.get('provided_quantity_fields') or [])
    on_hand=raw.get('on_hand_qty')
    available=raw.get('available_qty')
    return on_hand,available,('on_hand_qty' in provided and on_hand is not None),('available_qty' in provided and available is not None)

def _menu_inventory_scope(actor, warehouses, providers):
    """Resolve only scopes from active roles that grant this report menu."""
    from apps.permissions.models import DataScope,Permission,RoleResourcePolicy
    from apps.permissions.services import effective_permissions,inactive_permission_codes
    from apps.permissions.resource_policies import active_bindings
    from apps.masterdata.models import StoreMaster
    if actor.is_superuser:return None,None
    menu_permission='menu.sales_management.inventory_age_turnover.view'
    if menu_permission in inactive_permission_codes():return set(),[]
    active_roles=active_bindings(actor).values_list('role_id',flat=True)
    role_ids=set(effective_permissions().filter(code=menu_permission,permission_type=Permission.PermissionType.MENU,roles__id__in=active_roles).values_list('roles__id',flat=True))
    if not role_ids:return set(),[]
    scopes=list(DataScope.objects.filter(tenant_id=actor.tenant_id,role_id__in=role_ids,role__status='active').values('scope_type','config','role_id'))
    policies=list(RoleResourcePolicy.objects.filter(tenant_id=actor.tenant_id,role_id__in=role_ids,resource_code='commerce.inventory',permission_code__in=['*',menu_permission,'sales_management.view']).values('role_id','permission_code','scope_type','config'))
    overrides={}
    priority={'*':0,'sales_management.view':1,menu_permission:2}
    for row in sorted(policies,key=lambda x:priority.get(x['permission_code'],0)):overrides[row['role_id']]={**row,'source':'resource_policy'}
    scopes=[s for s in scopes if s['role_id'] not in overrides]+list(overrides.values())
    if not scopes or any(s.get('scope_type')==DataScope.ScopeType.ALL for s in scopes):return None,None
    allowed_pairs=set();rules=[]
    tenant_ids=set(warehouses)
    for scope in scopes:
        if scope.get('scope_type')!='custom':continue
        config=scope.get('config') or {}
        supported={'warehouse_ids','sku_ids','spu_ids','platforms','regions','store_ids'}
        if not config or set(config)-supported:continue
        wids=set(config['warehouse_ids']) if 'warehouse_ids' in config else tenant_ids
        wids &= tenant_ids
        plats=set(str(x) for x in config['platforms']) if 'platforms' in config else set(providers)
        plats &= set(providers)
        sites=None
        if config.get('regions'):sites=set(str(x).upper() for x in config['regions'])
        if 'store_ids' in config:
            stores=set(str(x).upper() for x in StoreMaster.objects.filter(
                tenant_id=actor.tenant_id,pk__in=config['store_ids']).values_list('country_code',flat=True))
            sites=stores if sites is None else sites&stores
        sku_ids=set(config['sku_ids']) if 'sku_ids' in config else None
        spu_ids=set(config['spu_ids']) if 'spu_ids' in config else None
        for wid in wids:
            if sites is not None and str(warehouses[wid].country_code).upper() not in sites:continue
            for platform in plats:
                allowed_pairs.add((wid,platform))
                rules.append((wid,platform,sku_ids,spu_ids))
    return allowed_pairs,rules

def current_rows(actor, now):
    warehouses={w.pk:w for w in WarehouseMaster.objects.filter(tenant_id=actor.tenant_id)}
    if not warehouses:return None,{'source':'legacy','reason':'no_active_warehouses'}
    source_scope='warehouse_sources_v1'
    from apps.commerce.published_inventory_models import InventoryPublishedBatch
    providers=set(InventoryPublishedBatch.objects.filter(tenant_id=actor.tenant_id,published=True,warehouse_id__in=warehouses).values_list('platform',flat=True))
    allowed_pairs,scope_rules=_menu_inventory_scope(actor,warehouses,providers)
    enabled=enabled_for(actor.tenant_id)
    if not enabled:
        # A tenant-wide legacy reader cannot honor warehouse/platform scopes.
        # Fail closed for a scoped menu grant until its public source is enabled.
        if allowed_pairs is not None:return [],{'source':'unavailable','status':'unavailable','reason':'scoped_public_source_disabled','scope_restricted':True}
        return None, {'source':'legacy','reason':'disabled'}
    from apps.commerce.inventory_warehouse_sources import select_warehouse_batches, read_warehouse_frozen
    if allowed_pairs is not None:
        warehouses={wid:w for wid,w in warehouses.items() if any(pair[0]==wid for pair in allowed_pairs)}
    if not warehouses:return [],{'source':'published_inventory_batches','mixed_sources':True,'status':'unavailable','reason':'no_authorized_warehouse','scope_restricted':allowed_pairs is not None,'history_scope_restricted':allowed_pairs is not None}
    pairs=allowed_pairs if allowed_pairs is not None else None
    selection=select_warehouse_batches(tenant_id=actor.tenant_id,warehouse_ids=list(warehouses),platform=source_scope,cutoff=now,allowed_source_pairs=pairs)
    frozen=list(read_warehouse_frozen(tenant_id=actor.tenant_id,authorized_warehouse_ids=list(warehouses),platform=source_scope,token=selection['token'],include_virtual=True,authorized_source_pairs=pairs))
    ids={r.internal_sku_id for r in frozen if r.internal_sku_id}
    source_by_batch=dict(InventoryPublishedBatch.objects.filter(tenant_id=actor.tenant_id,pk__in=selection['selected_batch_ids']).values_list('pk','platform'))
    products={s.pk:s for s in ProductSKU.objects.filter(tenant_id=actor.tenant_id,pk__in=ids)}
    rows=[];unknown_quantity_rows=0;unknown_on_hand_rows=0;unknown_quantity_warehouses=set();unknown_quantity_countries=set()
    for observation in frozen:
        raw=dict(observation.payload);s=products.get(observation.internal_sku_id);w=warehouses[raw['warehouse_id']]
        source_platform=source_by_batch[observation.batch_id]
        if scope_rules is not None and not any(
            wid==raw['warehouse_id'] and platform==source_platform and
            (sku_ids is None or observation.internal_sku_id in sku_ids) and
            (spu_ids is None or (s and s.spu_id in spu_ids))
            for wid,platform,sku_ids,spu_ids in scope_rules):continue
        raw.update(id=observation.pk,warehouse__name=w.name,source_platform=source_platform,snapshot_at_utc=datetime.fromisoformat(raw['snapshot_at_utc']))
        for field in ['sku_code','legacy_sku_code','product_name','image_url','inventory_type']:
            raw['internal_sku__'+field]=getattr(s,field,None) if s else None
        # Unknown quantities affect this row only. Keep valid facts from every
        # other source and expose coverage; never fall back the whole tenant.
        on_hand,available,on_hand_known,available_known=_quantity_facts(raw)
        if not on_hand_known:
            unknown_quantity_rows+=1;unknown_on_hand_rows+=1;unknown_quantity_warehouses.add(raw['warehouse_id']);unknown_quantity_countries.add(str(raw.get('site_code') or '').upper());continue
        raw['on_hand_qty']=on_hand
        if not available_known:
            unknown_quantity_rows+=1;unknown_quantity_warehouses.add(raw['warehouse_id']);raw['available_qty']=None
        else:raw['available_qty']=available
        rows.append(raw)
    sku_restricted=bool(scope_rules is not None)
    missing_countries={str(warehouses[wid].country_code or '').upper() for wid in selection['missing_warehouse_ids'] if wid in warehouses}
    partial_countries=sorted((unknown_quantity_countries|missing_countries)-{''})
    return rows,{'source':'published_inventory_batches','mixed_sources':True,'status':'partial' if selection['missing_warehouse_ids'] or unknown_quantity_rows else 'available','warehouse_sources':selection['warehouse_sources'],'missing_warehouse_ids':selection['missing_warehouse_ids'],'unknown_quantity_rows':unknown_quantity_rows,'unknown_on_hand_rows':unknown_on_hand_rows,'unknown_quantity_warehouse_ids':sorted(unknown_quantity_warehouses),'unknown_quantity_country_codes':sorted(unknown_quantity_countries), 'partial_country_codes':partial_countries,'warehouse_country_codes':{str(wid):str(w.country_code or '').upper() for wid,w in warehouses.items()},'selected_batch_ids':selection['selected_batch_ids'],'selection_token':selection['token'],'authorized_source_pairs':sorted(allowed_pairs) if allowed_pairs is not None else None,'scope_restricted':allowed_pairs is not None,'history_scope_restricted':allowed_pairs is not None,'history_source':'legacy_daily_estimator','age_basis':'FIFO estimate, not actual lot age'}


def source_generation(tenant_id, now=None, *, canonical=False):
    if not enabled_for(tenant_id):return 'legacy-v1'
    import hashlib,json
    from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
    from django.utils import timezone
    from apps.masterdata.models import CountrySiteMaster
    from apps.masterdata.models import WarehouseMaster
    from apps.commerce.inventory_warehouse_sources import select_warehouse_batches
    from apps.commerce.published_inventory_models import InventoryPublishedBatch,InventoryPublishedRow
    now=now or timezone.now()
    if timezone.is_naive(now):raise ValueError('Age generation requires aware business time')
    warehouse_rows=list(WarehouseMaster.objects.filter(tenant_id=tenant_id).order_by('pk').values('id','country_code'))
    warehouses=sorted(x['id'] for x in warehouse_rows)
    chosen=select_warehouse_batches(tenant_id=tenant_id,warehouse_ids=warehouses,platform='warehouse_sources_v1',cutoff=now) if warehouses else {'selected_batch_ids':[],'missing_warehouse_ids':[],'warehouse_sources':{}}
    batches=list(InventoryPublishedBatch.objects.filter(tenant_id=tenant_id,pk__in=chosen['selected_batch_ids'],published=True).order_by('warehouse_id','pk').values('warehouse_id','pk','platform','content_hash'))
    codes={str(x['country_code'] or '').upper() for x in warehouse_rows}
    codes.update(str(x or '').upper() for x in InventoryPublishedRow.objects.filter(batch_id__in=chosen['selected_batch_ids']).order_by().values_list('payload__site_code',flat=True).distinct())
    business_days={}
    for country in CountrySiteMaster.objects.filter(tenant_id=tenant_id,country_code__in=codes).order_by('-pk'):
        try:day=now.astimezone(ZoneInfo(country.timezone)).date();basis='country_timezone'
        except (TypeError,ValueError,ZoneInfoNotFoundError):day=now.date();basis='original_unknown_timezone_fallback'
        business_days[country.country_code.upper()]={'timezone':country.timezone,'as_of_day':day.isoformat(),'basis':basis}
    for code in codes-set(business_days):business_days[code]={'timezone':None,'as_of_day':now.date().isoformat(),'basis':'original_unknown_country_fallback'}
    scope={'version':'age-public-source-v3-all-published-providers','tenant_id':tenant_id,'warehouse_ids':warehouses,'warehouse_sources':chosen['warehouse_sources'],'selected_batches':batches,'missing_warehouse_ids':sorted(chosen['missing_warehouse_ids']),'business_days':business_days}
    return 'public-v3-'+hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def daily_inventory(actor,countries,current,days,now,selection):
    if selection.get('source')!='published_inventory_batches':return None,{'source':'legacy_daily_estimator','reason':'current_source_legacy'}
    from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
    from apps.commerce.inventory_warehouse_sources import select_warehouse_batches,read_warehouse_frozen
    from django.utils import timezone
    expected=defaultdict(set)
    for row in current:
        if row['sku_id']:expected[(row['country_code'],row['sku_id'])].add(row['warehouse_id'])
    country_warehouses=defaultdict(set)
    for warehouse_id,code in selection.get('warehouse_country_codes',{}).items():
        if code:country_warehouses[code].add(int(warehouse_id))
    for row in current:country_warehouses[row['country_code']].add(row['warehouse_id'])
    totals={}
    for code,country in countries.items():
        keys=[k for k in expected if k[0]==code]
        if selection.get('history_scope_restricted'):
            for key in keys:totals[key]={'average':None,'covered_days':0}
            continue
        try:zone=ZoneInfo(country.timezone)
        except (TypeError,ValueError,ZoneInfoNotFoundError):
            for key in keys:totals[key]={'average':None,'covered_days':0}
            continue
        warehouses=sorted(country_warehouses[code])
        values=defaultdict(lambda:defaultdict(list))
        observed_dates=defaultdict(set)
        end=now.astimezone(zone).date()-timedelta(days=1)
        for offset in range(days):
            day=end-timedelta(days=offset)
            cutoff=datetime.combine(day+timedelta(days=1),time.min,tzinfo=zone)-timedelta(microseconds=1)
            allowed_pairs=selection.get('authorized_source_pairs')
            historical_pairs={(w,p) for w,p in allowed_pairs if w in warehouses} if allowed_pairs is not None else None
            selected=select_warehouse_batches(tenant_id=actor.tenant_id,warehouse_ids=warehouses,platform='warehouse_sources_v1',cutoff=cutoff,allowed_source_pairs=historical_pairs)
            observations=defaultdict(dict);unknown_observations=set()
            rows=read_warehouse_frozen(tenant_id=actor.tenant_id,authorized_warehouse_ids=warehouses,platform='warehouse_sources_v1',token=selected['token'],include_virtual=False,authorized_source_pairs=historical_pairs)
            for row in rows:
                raw=row.payload;sku=row.internal_sku_id
                if (code,sku) not in expected:continue
                if 'on_hand_qty' not in set(raw.get('provided_quantity_fields') or []) or raw.get('on_hand_qty') is None:
                    unknown_observations.add((sku,raw['warehouse_id']));continue
                wh=raw['warehouse_id']
                completed=(selected.get('completed_at') or {}).get(wh) or (selected.get('completed_at') or {}).get(str(wh))
                if isinstance(completed,str):completed=datetime.fromisoformat(completed)
                if completed is None or completed.astimezone(zone).date()!=day:continue
                observations[sku][wh]=observations[sku].get(wh,0)+raw['on_hand_qty']
            for key in keys:
                warehouses_for_sku=expected[key];observed=observations[key[1]]
                for warehouse,value in observed.items():
                    values[key][warehouse].append(value);observed_dates[key].add(day)
        for key in keys:
            series=values[key];averages=[sum(v)/len(v) for v in series.values() if v]
            totals[key]={'average':sum(averages) if averages else None,'covered_days':len(observed_dates[key]),'warehouse_observed_days':{str(w):len(v) for w,v in series.items()}}
    return totals,{'source':'published_inventory_batches','mixed_sources':True,'cutoff_basis':'country_local_day_end_source_completed_at','days':days}


def enabled_for(tenant_id):
    policy=getattr(settings,'INVENTORY_AGE_PUBLIC_SOURCE_TENANT_IDS',None)
    return getattr(settings,'INVENTORY_AGE_PUBLIC_SOURCE',True) is True and (policy is None or tenant_id in policy)
