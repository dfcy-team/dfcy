"""Explicitly routed rollup task; scheduling is installed only after release gates."""
from celery import shared_task
from django.conf import settings
from .inventory_dashboard_precompute import build_core

@shared_task(name='sales_management.build_inventory_dashboard_core',ignore_result=False)
def build_inventory_dashboard_core(tenant_id,platform,warehouse_ids,scope_fingerprint,category_id=None,include_virtual=False,start_date=None,end_date=None,actor_id=None,site_code=None):
    if not getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_ENABLED',False):return {'status':'disabled'}
    allowed=getattr(settings,'INVENTORY_DASHBOARD_PRECOMPUTE_TENANT_IDS',[])
    if tenant_id not in allowed:return {'status':'forbidden'}
    from apps.masterdata.models import WarehouseMaster
    ids=set(warehouse_ids)
    if set(WarehouseMaster.objects.filter(tenant_id=tenant_id,pk__in=ids).values_list('pk',flat=True))!=ids:raise ValueError('Foreign warehouse')
    from .inventory_dashboard_precompute_enrichment import _dashboard_cache
    return build_core(cache=_dashboard_cache(),tenant_id=tenant_id,platform=platform,warehouse_ids=ids,scope_fingerprint=scope_fingerprint,category_id=category_id,include_virtual=include_virtual,start_date=start_date,end_date=end_date,actor_id=actor_id,site_code=site_code)
