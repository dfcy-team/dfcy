"""SPU assignment routing; country/marketplace access is independent of WMS provider."""
from copy import copy,deepcopy
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import Prefetch
from rest_framework.exceptions import ValidationError
from apps.products.models import ProductSKU
from apps.masterdata.models import WarehouseMaster,CountrySiteMaster,StoreMaster
from apps.permissions.services import get_permission_data_scopes
from apps.sales_management.scopes import filter_sales_queryset
from apps.commerce.country_decisions import INVENTORY,SALES
from .owner_partition import partition_no_sales_rows

PRIVATE='_owner_routing'

def owner_model():
    try:return apps.get_model('products','ProductSPUAssignment')
    except LookupError as exc:raise ValidationError('SPU负责人档案尚未接入') from exc

def ownership_ready():
    model=owner_model()
    needed={model._meta.db_table,model.owners.through._meta.db_table}
    if not needed<=set(connection.introspection.table_names()):raise ValidationError('SPU负责人档案尚未上线，请先完成档案迁移')
    return model

def original(report):return getattr(report,'_owner_source_report',report)
def is_owner_report(report):return original(report).payload.get(PRIVATE,{}).get('mode')=='spu_owners'

def _ids(values):
    if not isinstance(values,(list,tuple,set)):return set()
    return {int(v) for v in values if not isinstance(v,bool) and str(v).isdigit() and int(v)>0}

def _inventory_gate(scopes,row,spu_id,warehouse_ids,stores,sites):
    if row.get('warehouse_id') not in warehouse_ids:return False
    if scopes is None:return True
    country=str(row.get('country_code') or '').strip().upper()
    supported={'warehouse_ids','sku_ids','spu_ids','platforms','regions','store_ids','site_ids'}
    for scope in scopes:
        if scope.get('scope_type')!='custom':continue
        config=scope.get('config') or {}
        if not config or set(config)-supported:continue
        valid=True;constrained=False
        for name,value in [('warehouse_ids',row.get('warehouse_id')),('sku_ids',row.get('sku_id')),('spu_ids',spu_id)]:
            if name in config:constrained=True;valid &= value in _ids(config[name])
        if 'platforms' in config:
            constrained=True;valid &= row.get('inventory_provider') in config['platforms']
        if 'regions' in config:
            constrained=True;valid &= country in {str(x).strip().upper() for x in config['regions']}
        if 'site_ids' in config:
            constrained=True;ids=_ids(config['site_ids'])
            valid &= bool(ids) and ids<=set(sites) and country in {sites[i] for i in ids if i in sites}
        if 'store_ids' in config:
            constrained=True;ids=_ids(config['store_ids'])
            valid &= bool(ids) and country in {stores[i] for i in ids if i in stores}
        if constrained and valid:return True
    return False

def routing_for(tenant_id,rows,only_users=None,access_user=None):
    model=owner_model()
    sku_ids={r['sku_id'] for r in rows if type(r.get('sku_id')) is int and r['sku_id']>0}
    products=list(ProductSKU.objects.filter(tenant_id=tenant_id,spu__tenant_id=tenant_id,pk__in=sku_ids).values('id','spu_id','spu__spu_code','spu__legacy_spu_code','spu__product_name'))
    sku_spu={p['id']:p['spu_id'] for p in products}
    projection={str(p['id']):p for p in products}
    user_query=get_user_model().objects.filter(tenant_id=tenant_id,is_active=True,user_type='internal')
    if only_users is not None:user_query=user_query.filter(pk__in=only_users)
    assignments=model.objects.filter(spu__tenant_id=tenant_id,spu_id__in=set(sku_spu.values()))
    if only_users is not None:assignments=assignments.filter(owners__pk__in=only_users).distinct()
    assignments=assignments.prefetch_related(Prefetch('owners',queryset=user_query))
    users={};owners={}
    for assignment in assignments:
        people=list(assignment.owners.all())
        owners[assignment.spu_id]=[p.pk for p in people]
        users.update({p.pk:p for p in people})
    if access_user is not None:
        users={access_user.pk:access_user};owners={spu:[access_user.pk] for spu in sku_spu.values()}
    warehouses=set(WarehouseMaster.objects.filter(tenant_id=tenant_id,pk__in={r.get('warehouse_id') for r in rows}).values_list('pk',flat=True))
    stores={pk:str(code).strip().upper() for pk,code in StoreMaster.objects.filter(tenant_id=tenant_id).values_list('pk','country_code')}
    sites={pk:str(code).strip().upper() for pk,code in CountrySiteMaster.objects.filter(tenant_id=tenant_id).values_list('pk','country_code')}
    channels={};scopes={}
    for pk,user in users.items():
        permission_cache={}
        scoped_stores=filter_sales_queryset(user,SALES,StoreMaster.objects.filter(tenant_id=tenant_id,status='active',platform__tenant_id=tenant_id,platform__status='active'),{'store_ids':'id','platforms':'platform__platform_type','regions':'country_code'},permission_cache=permission_cache)
        channels[pk]={(str(c).strip().upper(),str(p).strip().lower()) for c,p in scoped_stores.values_list('country_code','platform__platform_type') if c and p}
        values=get_permission_data_scopes(user,INVENTORY,cache=permission_cache,resource_code='commerce.inventory')
        scopes[pk]=None if user.is_superuser or any(v.get('scope_type')=='all' for v in values) else values
    def permits(pk,row,spu):
        if row.get('spu_id') is not None and row['spu_id']!=spu:return False
        return _inventory_gate(scopes[pk],row,spu,warehouses,stores,sites)
    partitions=partition_no_sales_rows(rows,sku_spu,owners,channels,permits)
    return users,partitions,projection

def prepare_owner_snapshot(setting,snapshot,source_payload):
    ownership_ready();snapshot=deepcopy(snapshot)
    provider_map=(source_payload.get('inventory_source') or {}).get('warehouse_sources') or {}
    for row in snapshot['rows']:
        row['country_code']=str(row.get('country_code') or '').strip().upper()
        row['inventory_provider']=provider_map.get(str(row.get('warehouse_id')),provider_map.get(row.get('warehouse_id')))
    users,partitions,projection=routing_for(setting.tenant_id,snapshot['rows'])
    for row in snapshot['rows']:
        item=projection.get(str(row.get('sku_id')))
        if item:row['spu_id']=item['spu_id']
    snapshot[PRIVATE]={'mode':'spu_owners','partitions':partitions,'owner_names':{str(pk):u.full_name or u.username for pk,u in users.items() if str(pk) in partitions}}
    return [users[int(pk)] for pk in partitions],snapshot,projection

def current_partition(user,report):
    report=original(report)
    if not (getattr(user,'is_authenticated',False) and user.is_active and user.user_type=='internal' and user.tenant_id==report.reminder.tenant_id and user.pk in report.recipient_ids):return None
    cache=getattr(report,'_owner_request_partitions',{})
    if user.pk in cache:return cache[user.pk]
    frozen=report.payload.get(PRIVATE,{}).get('partitions',{}).get(str(user.pk),{})
    if not frozen:return None
    all_rows=report.payload.get('rows',[])
    frozen_indices=[i for i in frozen.get('row_indices',[]) if type(i)is int and 0<=i<len(all_rows)]
    _,now,_=routing_for(user.tenant_id,[all_rows[i] for i in frozen_indices],{user.pk})
    now=now.get(str(user.pk),{})
    indices=[];platforms={}
    for sub_index in now.get('row_indices',[]):
        index=frozen_indices[sub_index]
        values=set(frozen.get('platforms_by_row',{}).get(str(index),[]))&set(now.get('platforms_by_row',{}).get(str(sub_index),[]))
        if values:indices.append(index);platforms[str(index)]=sorted(values)
    result={'row_indices':indices,'platforms_by_row':platforms} if indices else None
    cache[user.pk]=result;report._owner_request_partitions=cache
    return result

def owner_is_recipient(user,report):return current_partition(user,report) is not None

def _project(report,partition,owner_id=None):
    base=original(report);view=copy(base);view._owner_source_report=base;view._owner_recipient_id=owner_id
    payload={k:deepcopy(v) for k,v in base.payload.items() if k not in {PRIVATE,'rows'}}
    if partition is None:rows=deepcopy(base.payload.get('rows',[]))
    else:
        rows=[]
        for index in partition.get('row_indices',[]):
            if type(index)is not int or not 0<=index<len(base.payload.get('rows',[])):continue
            row=deepcopy(base.payload['rows'][index]);row['platform_types']=partition['platforms_by_row'].get(str(index),[]);rows.append(row)
    payload['country_codes']=sorted({r.get('country_code') for r in rows if r.get('country_code')})
    payload.update(rows=rows,sku_count=len({(r.get('country_code'),r.get('sku_id')) for r in rows}),row_count=len(rows),on_hand=sum(r.get('on_hand') or 0 for r in rows))
    view.payload=payload
    view._owner_name=base.payload.get(PRIVATE,{}).get('owner_names',{}).get(str(owner_id),'')
    return view

def project_report(report,user,administrator=False):
    if not is_owner_report(report):return report
    if administrator:
        base=original(report)
        _,parts,_=routing_for(user.tenant_id,base.payload.get('rows',[]),access_user=user)
        return _project(base,parts.get(str(user.pk),{'row_indices':[],'platforms_by_row':{}}))
    part=current_partition(user,report)
    if not part:raise ValidationError('当前SPU负责人或国家、平台数据权限已变更')
    return _project(report,part,user.pk)

def owner_group_reports(report,user,administrator=False):
    if not is_owner_report(report):return [report]
    if not administrator:return [project_report(report,user)]
    base=original(report);parts=base.payload[PRIVATE]['partitions']
    permitted=project_report(base,user,administrator=True)
    _,admin_parts,_=routing_for(user.tenant_id,base.payload.get('rows',[]),access_user=user)
    admin_part=admin_parts.get(str(user.pk),{'row_indices':[],'platforms_by_row':{}})
    allowed=set(admin_part['row_indices'])
    views=[]
    for pk,part in parts.items():
        indices=[i for i in part['row_indices'] if i in allowed]
        filtered={'row_indices':indices,'platforms_by_row':{str(i):sorted(set(part['platforms_by_row'].get(str(i),[])) & set(admin_part['platforms_by_row'].get(str(i),[]))) for i in indices}}
        if indices:views.append(_project(base,filtered,int(pk)))
    assigned={index for part in parts.values() for index in part.get('row_indices',[])}
    unassigned=[i for i in range(len(base.payload.get('rows',[]))) if i not in assigned and i in allowed]
    if unassigned:
        view=_project(base,{'row_indices':unassigned,'platforms_by_row':{}},0);view._owner_name='未分配';views.append(view)
    return views

def owner_group_key(report,key):
    pk=getattr(report,'_owner_recipient_id',None)
    return key+':owner:'+str(pk) if pk is not None else key


def filter_owner_issues(user,queryset):
    """Neutral progress events expose no business rows; gate them in SQL."""
    from django.db.models import Q
    from .services import tenant_administrator
    if tenant_administrator(user,user.tenant_id):return queryset
    from .models import Delivery,ReportSPUCase
    cases=ReportSPUCase.objects.filter(report__payload___owner_routing__mode='spu_owners')
    deliveries=Delivery.objects.filter(report__payload___owner_routing__mode='spu_owners',channel='internal',issue_id__isnull=False)
    source=Q(pk__in=cases.values('issue_id'))|Q(pk__in=deliveries.values('issue_id'))
    own=Q(pk__in=cases.filter(group_key__endswith=':owner:'+str(user.pk)).values('issue_id'))|Q(pk__in=deliveries.filter(recipient_id=user.pk).values('issue_id'))
    return queryset.filter(~source|own).distinct()

def owner_issue(issue):
    from .models import Delivery,ReportSPUCase
    return Delivery.objects.filter(issue=issue,report__payload___owner_routing__mode='spu_owners').exists() or ReportSPUCase.objects.filter(issue=issue,report__payload___owner_routing__mode='spu_owners').exists()
