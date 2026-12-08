"""Run with threshold_real_settings to exercise the real settings candidate ORM."""
import csv
import io
import pytest
from django.apps import apps
from django.core.cache import cache
from tests.test_inventory_age_drilldown import setup_report
from tests.test_inventory_age_turnover import URL, _reader
from tests.test_sales_management import client_for, create_scope

pytestmark=[pytest.mark.django_db,pytest.mark.skipif(not apps.is_installed('apps.inventory_notifications'),reason='inventory settings candidate is not installed in this standalone worktree')]


def test_real_settings_are_tenant_isolated_and_missing_record_uses_defaults():
    from apps.sales_management.inventory_age_turnover import _warning_config
    GeneralSetting=apps.get_model('inventory_notifications','GeneralSetting')
    a,*_=create_scope('setting-real-a');b,*_=create_scope('setting-real-b');empty,*_=create_scope('setting-real-empty')
    GeneralSetting.objects.create(tenant=a,age_warning_days=120,turnover_warning_days=60)
    GeneralSetting.objects.create(tenant=b,age_warning_days=300,turnover_warning_days=200)
    assert _warning_config(a.pk)['signature']=='age:120:turnover:60'
    assert _warning_config(b.pk)['signature']=='age:300:turnover:200'
    assert _warning_config(empty.pk)['signature']=='age:180:turnover:90'
    assert _warning_config(a.pk)['source']=='inventory_settings'


def test_real_orm_save_changes_next_report_and_old_drill_and_csv_get_409(monkeypatch,settings):
    from apps.sales_management import inventory_age_turnover as report
    from apps.permissions.services import check_user_permission
    GeneralSetting=apps.get_model('inventory_notifications','GeneralSetting')
    settings.INVENTORY_AGE_ASYNC_BUILD=False
    tenant,*_=create_scope('setting-real-api');actor=_reader(tenant,'setting-real-reader')
    assert not check_user_permission(actor,'inventory.settings.manage')
    record=GeneralSetting.objects.create(tenant=tenant,age_warning_days=120,turnover_warning_days=60)
    payload,generation=setup_report(monkeypatch,tenant.pk)
    for r in payload['rows']:r['age']['batches']=[]
    payload['rows'][0]['age']['batches']=[{'age_days':120,'remaining_units':80},{'age_days':121,'remaining_units':20}]
    payload['rows'][1]['age']['batches']=[{'age_days':121,'remaining_units':50}]
    payload['rows'][1]['turnover']['days']=60
    payload['rows'][3]['age']['batches']=[{'age_days':200,'remaining_units':40}]
    cache.set(report._report_key(tenant.pk,30,actor),payload,timeout=None)
    api=client_for(actor);response=api.get(URL);assert response.status_code==200
    main=response.json()['data'];assert main['summary']['over180_units']==110 and main['summary']['slow_units']==100
    assert main['warning_config']['signature']=='age:120:turnover:60'
    query={'drilldown_metric':'over180_units','expected_generated_at':generation,'expected_config_signature':main['warning_config']['signature']}
    detail=api.get(URL,query).json()['data'];assert detail['drilldown']['total_units']==110
    download=api.get(URL,{**query,'export':'csv'});assert download.status_code==200
    rows=list(csv.reader(io.StringIO(download.content.decode('utf-8-sig'))));assert '超120天数量' in rows[0]
    assert sum(int(r[1]) for r in rows[1:])==110
    record.age_warning_days=121;record.turnover_warning_days=91;record.revision+=1
    record.save(update_fields=['age_warning_days','turnover_warning_days','revision'])
    for extra in ({},{'export':'csv'}):
        stale=api.get(URL,{**query,**extra});assert stale.status_code==409
        assert stale.json()['code']=='REPORT_SNAPSHOT_CHANGED'
    fresh=api.get(URL).json()['data']
    assert fresh['warning_config']['signature']=='age:121:turnover:91'
    assert fresh['summary']['over180_units']==40 and fresh['summary']['slow_units']==0
    assert payload['rows'][0]['age']['over180_units']==20
