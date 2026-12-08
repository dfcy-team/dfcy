from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.sales_management import inventory_age_turnover as report
from apps.sales_management import inventory_age_schedule as schedule
from tests.test_inventory_age_turnover import _reader, URL
from tests.test_sales_management import create_scope, client_for

pytestmark=pytest.mark.django_db


@pytest.fixture(autouse=True)
def setup(settings,monkeypatch):
    cache.clear()
    settings.INVENTORY_AGE_ASYNC_BUILD=True
    settings.INVENTORY_AGE_PRECOMPUTE_ENABLED=True
    monkeypatch.setattr(report,'_get_report_cache',lambda:cache)
    monkeypatch.setattr(report,'close_old_connections',lambda:None)
    monkeypatch.setattr(report.connections,'close_all',lambda:None)


def payload(*,age_hours=2):
    return {'rows':[],'excluded':[],'options':{},'notice':'','as_of':'2026-12-02T08:00:00+00:00',
            'generated_at':(timezone.now()-timedelta(hours=age_hours)).isoformat(),'scope':{}}


def test_stale_success_is_served_while_one_refresh_runs(monkeypatch):
    tenant,*_=create_scope('schedule-stale');actor=_reader(tenant,'schedule-stale-reader')
    key=report._report_key(tenant.pk,30,actor);old=payload();cache.set(key,old,timeout=None)
    start=Mock();monkeypatch.setattr(report,'_start_build',start)
    first=client_for(actor).get(URL);second=client_for(actor).get(URL)
    assert first.status_code==second.status_code==200
    assert first.json()['data']['generated_at']==old['generated_at']
    assert first.json()['data']['refresh']=={'status':'refreshing','stale':True,'scheduled_every_minutes':60,'last_failed_at':None}
    assert start.call_count==1
    assert cache.get(f'age-turnover:active-v3:{tenant.pk}:{actor.pk}')=={'tenant_id':tenant.pk,'actor_id':actor.pk}


def test_failed_refresh_preserves_success_and_exposes_failed_status(monkeypatch):
    tenant,*_=create_scope('schedule-fail');actor=_reader(tenant,'schedule-fail-reader')
    key=report._report_key(tenant.pk,30,actor);old=payload();cache.set(key,old,timeout=None);cache.set(key+':building','token',60)
    monkeypatch.setattr(report,'_build',Mock(side_effect=RuntimeError('private SQL detail')))
    report._build_in_background(actor.pk,tenant.pk,30,key,'token')
    assert cache.get(key)==old and cache.get(key+':building') is None
    response=client_for(actor).get(URL)
    assert response.status_code==200 and response.json()['data']['refresh']['status']=='failed'
    assert 'private SQL' not in str(response.json())


def test_hourly_refresh_replaces_old_result_with_completed_time(monkeypatch):
    tenant,*_=create_scope('schedule-success');actor=_reader(tenant,'schedule-success-reader')
    key=report._report_key(tenant.pk,30,actor);old=payload();cache.set(key,old,timeout=None)
    build=Mock(return_value={**old,'notice':'new result'});monkeypatch.setattr(report,'_build',build)
    schedule.refresh_inventory_age_snapshot.run(actor.pk,tenant.pk,30)
    result=cache.get(key)
    assert result['notice']=='new result' and result['generated_at']>old['generated_at']
    assert not report._is_stale(result)
    assert schedule.refresh_inventory_age_snapshot.run(actor.pk,tenant.pk,30)=='fresh'
    assert build.call_count==1


def test_hourly_dispatches_both_windows_only_when_stale(monkeypatch):
    tenant,*_=create_scope('dispatch-one');actor=_reader(tenant,'dispatch-reader-one')
    other,*_=create_scope('dispatch-two');second=_reader(other,'dispatch-reader-two')
    monkeypatch.setattr(report,'_active_scopes',lambda _:iter([{'tenant_id':tenant.pk,'actor_id':actor.pk},{'tenant_id':other.pk,'actor_id':second.pk}]))
    cache.set(report._report_key(tenant.pk,30,actor),payload(age_hours=0),timeout=None)
    enqueue=Mock();monkeypatch.setattr(schedule.refresh_inventory_age_snapshot,'apply_async',enqueue)
    assert schedule.precompute_inventory_age.run()=={'queued':3}
    assert {tuple(c.kwargs['args']) for c in enqueue.call_args_list}=={(actor.pk,tenant.pk,90),(second.pk,other.pk,30),(second.pk,other.pk,90)}



def test_scheduled_actor_must_still_belong_to_tenant_and_have_menu(monkeypatch):
    tenant,*_=create_scope('schedule-deny');actor=_reader(tenant,'schedule-deny-reader')
    other,*_=create_scope('schedule-other');key=report._report_key(other.pk,30)
    build=Mock();monkeypatch.setattr(report,'_build',build)
    monkeypatch.setattr(report,'_active_scopes',lambda *args:iter([]))
    schedule.refresh_inventory_age_snapshot.run(actor.pk,other.pk,30)
    assert not build.called and cache.get(key) is None
    monkeypatch.setattr(report,'check_user_permission',lambda *_:False)
    schedule.refresh_inventory_age_snapshot.run(actor.pk,tenant.pk,30)
    assert not build.called and cache.get(report._report_key(tenant.pk,30)) is None


def test_revoked_last_viewer_falls_back_to_another_authorized_viewer(monkeypatch):
    tenant,*_=create_scope('schedule-fallback')
    stopped=_reader(tenant,'stopped-reader');stopped.is_active=False;stopped.save()
    reader=_reader(tenant,'still-active-reader')
    monkeypatch.setattr(report,'_active_scopes',lambda *args:iter([{'tenant_id':tenant.pk,'actor_id':reader.pk}]))
    build=Mock(return_value=payload());monkeypatch.setattr(report,'_build',build)
    schedule.refresh_inventory_age_snapshot.run(stopped.pk,tenant.pk,30)
    assert build.call_count==1 and build.call_args.args[0].pk==reader.pk


def test_failure_status_persists_after_retry_cooldown():
    key=report._report_key(1,30)
    failure={'type':'TimeoutError','at':(timezone.now()-timedelta(minutes=6)).isoformat()}
    cache.set(key+':error',failure,timeout=None)
    assert not report._retry_blocked(failure)
    assert report._refresh_status(cache,key,payload())['last_failed_at']==failure['at']
    assert report._refresh_status(cache,key,payload())['status']=='failed'


def test_hourly_schedule_and_tasks_use_isolated_report_queue(settings):
    from config.settings import base
    assert base.CELERY_TASK_ROUTES['sales.inventory_age.*']=={'queue':'inventory-reports'}
    entry=base.CELERY_BEAT_SCHEDULE['precompute-inventory-age-turnover']
    assert entry['schedule']==3600.0 and entry['options']['queue']=='inventory-reports'


def test_precompute_can_be_disabled_without_queue_writes(settings,monkeypatch):
    settings.INVENTORY_AGE_PRECOMPUTE_ENABLED=False
    enqueue=Mock();monkeypatch.setattr(schedule.refresh_inventory_age_snapshot,'apply_async',enqueue)
    assert schedule.precompute_inventory_age.run()=={'queued':0}
    assert not enqueue.called


def test_midnight_does_not_change_snapshot_key(monkeypatch):
    key=report._report_key(11,30)
    monkeypatch.setattr(report.timezone,'now',lambda:timezone.datetime(2027,1,1,tzinfo=timezone.get_default_timezone()))
    assert report._report_key(11,30)==key
    assert report._report_key(12,30)!=key and report._report_key(11,90)!=key
