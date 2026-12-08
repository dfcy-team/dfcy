"""Hourly refresh of tenant reports enrolled by authorized menu access."""
import uuid

from celery import shared_task
from django.conf import settings



@shared_task(name='sales.inventory_age.precompute', queue='inventory-reports', soft_time_limit=45, time_limit=55, ignore_result=True)
def precompute_inventory_age():
    from . import inventory_age_turnover as report
    if not getattr(settings,'INVENTORY_AGE_PRECOMPUTE_ENABLED',True):return {'queued':0}
    cache=report._get_report_cache()
    queued=0
    actors=set()
    for scope in report._active_scopes(cache):
        tenant_id=scope.get('tenant_id')
        actor_id=_authorized_actor(scope)
        if actor_id is not None:actors.add((tenant_id,actor_id))
    for tenant_id,actor_id in sorted(actors):
        from apps.accounts.models import CustomUser
        actor=CustomUser.objects.filter(pk=actor_id,tenant_id=tenant_id,is_active=True,user_type='internal').first()
        if actor is None:continue
        for days in (30,90):
            payload=cache.get(report._report_key(tenant_id,days,actor))
            if payload is not None and not report._is_stale(payload,max_age=3300):continue
            refresh_inventory_age_snapshot.apply_async(args=(actor_id,tenant_id,days),queue='inventory-reports',expires=3300)
            queued+=1
    return {'queued':queued}


def _authorized_actor(scope):
    from . import inventory_age_turnover as report
    from apps.accounts.models import CustomUser
    tenant_id,actor_id=scope.get('tenant_id'),scope.get('actor_id')
    if not isinstance(tenant_id,int) or not isinstance(actor_id,int):return None
    actor=CustomUser.objects.filter(pk=actor_id,tenant_id=tenant_id,is_active=True,user_type='internal').first()
    return actor.pk if actor and report.check_user_permission(actor,report.MENU_PERMISSION) else None


@shared_task(name='sales.inventory_age.refresh', queue='inventory-reports', soft_time_limit=240, time_limit=270, ignore_result=True)
def refresh_inventory_age_snapshot(actor_id, tenant_id, days):
    from . import inventory_age_turnover as report
    if not getattr(settings,'INVENTORY_AGE_PRECOMPUTE_ENABLED',True):return 'disabled'
    if type(days)is not int or (days not in (30,90,120) and not 121<=days<=36500) or not isinstance(tenant_id,int) or not isinstance(actor_id,int):return 'invalid_scope'
    cache=report._get_report_cache()
    if _authorized_actor({'actor_id':actor_id,'tenant_id':tenant_id}) is None:
        actor_id=next((pk for scope in report._active_scopes(cache,tenant_id) if (pk:=_authorized_actor(scope)) is not None),None)
        if actor_id is None:return 'no_authorized_actor'
    from apps.accounts.models import CustomUser
    actor=CustomUser.objects.filter(pk=actor_id,tenant_id=tenant_id,is_active=True,user_type='internal').first()
    if actor is None:return 'no_authorized_actor'
    key=report._report_key(tenant_id,days,actor)
    payload=cache.get(key)
    if payload is not None and not report._is_stale(payload,max_age=3300):return 'fresh'
    token=uuid.uuid4().hex
    if not cache.add(key+':building',token,timeout=report._LEASE_TTL):return 'already_running'
    # Actor activity, tenant and menu permission are rechecked inside the bounded
    # build, before reading any business data. A failed build keeps the old result.
    report._build_in_background(actor_id,tenant_id,days,key,token)
    return 'finished'
