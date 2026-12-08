"""Shared scoped report identity and read cache, independent of UI/estimation imports."""
from hashlib import sha256
from django.conf import settings
from django.core.cache import cache as default_cache
from django.core.cache.backends.redis import RedisCache
MENU_PERMISSION="menu.sales_management.inventory_age_turnover.view"
def _report_key(tenant_id, days, actor=None):
    while getattr(actor,"_actor",None) is not None:actor=actor._actor
    # Stable across midnight: a failed refresh must not hide yesterday's success.
    from .inventory_age_public_source import source_generation,enabled_for
    scope_signature=None
    if actor is not None:
        from apps.permissions.models import DataScope,Permission,RoleResourcePolicy
        from apps.permissions.services import effective_permissions
        from apps.permissions.resource_policies import active_bindings
        from apps.masterdata.models import StoreMaster
        active=active_bindings(actor).values_list('role_id',flat=True)
        roles=set(effective_permissions().filter(code=MENU_PERMISSION,permission_type=Permission.PermissionType.MENU,roles__id__in=active).values_list('roles__id',flat=True))
        grants=list(DataScope.objects.filter(tenant_id=tenant_id,role_id__in=roles,role__status='active').values('scope_type','config','role_id'))
        policies=list(RoleResourcePolicy.objects.filter(tenant_id=tenant_id,role_id__in=roles,resource_code='commerce.inventory',permission_code__in=['*',MENU_PERMISSION,'sales_management.view']).values('role_id','permission_code','scope_type','config'))
        overrides={}
        priority={'*':0,'sales_management.view':1,MENU_PERMISSION:2}
        for row in sorted(policies,key=lambda x:priority.get(x['permission_code'],0)):overrides[row['role_id']]={**row,'source':'resource_policy'}
        grants=[s for s in grants if s['role_id'] not in overrides]+list(overrides.values())
        # Bind store scopes to their current country mapping so a store move
        # changes the cached result identity as well as the next projection.
        store_ids={int(v) for g in grants for v in (g.get('config') or {}).get('store_ids',[]) if str(v).isdigit()}
        store_map=tuple(sorted(StoreMaster.objects.filter(tenant_id=tenant_id,pk__in=store_ids).values_list('pk','country_code')))
        sku_ids={int(v) for g in grants for v in (g.get('config') or {}).get('sku_ids',[]) if str(v).isdigit()}
        spu_ids={int(v) for g in grants for v in (g.get('config') or {}).get('spu_ids',[]) if str(v).isdigit()}
        product_map=()
        if sku_ids or spu_ids:
            from apps.products.models import ProductSKU
            from django.db.models import Q
            product_map=tuple(sorted(ProductSKU.objects.filter(tenant_id=tenant_id).filter(Q(pk__in=sku_ids)|Q(spu_id__in=spu_ids)).values_list('pk','spu_id')))
        scope_signature=(tuple(sorted((str(s.get('scope_type')),repr(s.get('config') or {}),str(s.get('role_id'))) for s in grants)),store_map,product_map)
    return 'age-turnover:menu-v10-observed-data:'+sha256(repr((tenant_id,getattr(actor,'pk',None),bool(getattr(actor,'is_superuser',False)),enabled_for(tenant_id),scope_signature,int(days),source_generation(tenant_id, canonical=True))).encode()).hexdigest()

def _get_report_cache():
    if not getattr(settings,"INVENTORY_AGE_ASYNC_BUILD",True):return default_cache
    broker=getattr(settings,"CELERY_BROKER_URL","")
    if not isinstance(broker,str) or not broker.startswith(("redis://","rediss://")):raise RuntimeError("shared_report_cache_required")
    return RedisCache(broker,{"TIMEOUT":120,"KEY_PREFIX":"inventory-age-turnover","OPTIONS":{"socket_connect_timeout":0.35,"socket_timeout":0.35}})
