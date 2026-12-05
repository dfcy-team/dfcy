"""Workbench-only read adapter. Other menus retain their independent policies."""
from django.conf import settings
from datetime import date,timedelta
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from apps.integrations.models import SyncJob
from apps.masterdata.models import WarehouseMaster

def enabled_for(tenant_id):
    return getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_ENABLED',False) is True and tenant_id in getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_TENANT_IDS',[])

def configured_warehouses(tenant_id, actor):
    jobs=SyncJob.objects.filter(tenant_id=tenant_id,integration_config__tenant_id=tenant_id,integration_config__platform='jifeng_wms',resource_type='inventory_snapshot',warehouse_authorization__tenant_id=tenant_id,warehouse_authorization__warehouse__tenant_id=tenant_id)
    from .inventory_dashboard_access import visible_inventory_snapshots
    visible = visible_inventory_snapshots(actor).filter(source_run__sync_job__integration_config__platform='jifeng_wms').order_by().values('warehouse_id')
    return list(WarehouseMaster.objects.filter(tenant_id=tenant_id,pk__in=jobs.values('warehouse_authorization__warehouse_id')).filter(pk__in=visible).order_by('code','pk').values('id','name','code','country_code'))

def _boolean(params,name,default='false'):
    value=str(params.get(name,default)).lower()
    if value not in ('true','false'):raise ValidationError({name:'必须为true或false。'})
    return value=='true'

def _positive(params,name):
    value=params.get(name)
    if value in (None,''):return None
    if isinstance(value,bool) or not str(value).isdigit() or int(value)<=0:raise ValidationError({name:'必须为正整数。'})
    return int(value)

def validate_query(params):
    _boolean(params,'include_virtual');_boolean(params,'force_refresh')
    _positive(params,'warehouse_id');_positive(params,'category_id')
    a,b=params.get('site_code'),params.get('country')
    if a and b and str(a).strip().casefold()!=str(b).strip().casefold():raise ValidationError({'country':'国家参数不一致。'})
    values={}
    for key in ('start_date','end_date'):
        raw=params.get(key)
        if raw in (None,''):values[key]=None;continue
        try:
            parsed=date.fromisoformat(str(raw))
            if parsed.isoformat()!=raw or not 1900<=parsed.year<=9998:raise ValueError()
        except (TypeError,ValueError):raise ValidationError({key:'日期必须为YYYY-MM-DD。'})
        values[key]=parsed
    end=values['end_date'] or timezone.localdate()
    begin=values['start_date'] or end-timedelta(days=13)
    if not 0<=(end-begin).days<=30:raise ValidationError({'start_date':'日期范围须为1至31天。'})
    section=params.get('subsection') or 'all'
    if section not in ('all','summary','warehouses','trend','age'):raise ValidationError({'subsection':'不支持的库存分区。'})
    if params.get('result_id') and _boolean(params,'force_refresh'):raise ValidationError({'result_id':'刷新时须移除旧结果标识。'})
    return section

def resolve_scope(tenant_id,params,warehouses):
    validate_query(params)
    site=str(params.get('site_code') or params.get('country') or '').strip()
    selected=[w for w in warehouses if not site or str(w['country_code']).casefold()==site.casefold()]
    warehouse_id=_positive(params,'warehouse_id')
    if warehouse_id:selected=[w for w in selected if w['id']==warehouse_id]
    return dict(tenant_id=tenant_id,platform='jifeng_wms',warehouse_ids=sorted({w['id'] for w in selected}),site_code=site.upper() or None,category_id=_positive(params,'category_id'),include_virtual=_boolean(params,'include_virtual'),start_date=params.get('start_date') or None,end_date=params.get('end_date') or None)

def read_workbench_core(request,*,cache):
    # Caller must run the unchanged workbench menu and dimension gates first.
    from .inventory_dashboard_access import resolve_inventory_access
    actor, fingerprint = resolve_inventory_access(request.user)
    if not enabled_for(actor.tenant_id):return None
    from .inventory_dashboard_precompute import read_core,read_core_section,scope_key
    from .inventory_dashboard_precompute_tasks import build_inventory_dashboard_core
    subsection=validate_query(request.query_params)
    metadata=configured_warehouses(actor.tenant_id, actor)
    spec=resolve_scope(actor.tenant_id,request.query_params,metadata)
    spec.update(actor_id=actor.pk, scope_fingerprint=fingerprint)
    if not spec['warehouse_ids']:
        return {'processing':False,'precompute':{'status':'source_not_configured','source':'published_inventory_batches','missing_warehouse_ids':[]},'snapshot':{'row_count':None,'refreshed_at':None},'totals':{key:None for key in ['on_hand','available','reserved','in_transit','defective','pending_putaway']},'options':{'countries':[],'warehouses':[],'categories':[]}}
    try:
        args=dict(cache=cache,**spec,result_id=request.query_params.get('result_id') or None)
        data=read_core(**args) if subsection=='all' else read_core_section(section=subsection,**args)
    except ValueError as exc:raise ValidationError({'result_id':str(exc)})
    status=data.get('precompute') or {}
    force=_boolean(request.query_params,'force_refresh')
    if not request.query_params.get('result_id') and (data.get('processing') or status.get('stale') or force):
        key,_=scope_key(**{key: value for key, value in spec.items() if key != "actor_id"})
        try:
            acquired=cache.add(key+':request',True,timeout=15)
        except Exception:acquired=False
        if acquired:
            try:
                build_inventory_dashboard_core.apply_async(kwargs=spec,queue='public-inventory-batches')
                data.setdefault('precompute',{})['refresh_requested']=True
            except Exception:
                # Retain last good result; missing results report a bounded retry.
                if data.get('processing'):data['precompute']['status']='queue_unavailable'
    site=request.query_params.get('site_code') or request.query_params.get('country')
    options={**(data.get('options') or {})}
    options['countries']=[{'code':code,'name':code} for code in sorted({w['country_code'] for w in metadata if w['country_code']})]
    options['warehouses']=[{key:w[key] for key in ('id','name','code')} for w in metadata if not site or str(w['country_code']).casefold()==str(site).casefold()]
    return {**data,'options':options}
