import csv
import io

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.sales_management.inventory_age_turnover import _metric_units
from tests.test_inventory_age_turnover import URL, _reader
from tests.test_sales_management import client_for, create_scope

pytestmark=pytest.mark.django_db


def row(key,warehouse,on_hand,over180,unknown,status,days):
    return {'key':key,'sku_id':1,'sku_code':'SKU','legacy_sku_code':'OLD','product_name':'Product',
      'image_url':'','country_code':'PH','warehouse_id':warehouse,'warehouse_name':f'W{warehouse}',
      'on_hand':on_hand,'available':on_hand,'snapshot_at':'2026-12-03T00:00:00+00:00',
      'age':{'average_days':120,'oldest_days':200,'over180_units':over180,'unknown_units':unknown},
      'turnover':{'status':status,'days':days},'forecast':{'status':'available','days':20}}


def setup_report(monkeypatch,tenant_id=None,actor=None):
    from apps.sales_management import inventory_age_turnover as report
    generated=timezone.now().isoformat()
    rows=[row('a',1,100,20,10,'available',91),row('b',2,50,0,50,'available',90),
          row('c',3,30,0,30,'unknown',None),row('d',4,40,40,0,'no_sales',0)]
    payload={'rows':rows,'excluded':[],'issues':[],'as_of':generated,'data_as_of':generated,'generated_at':generated,
       'notice':'notice','scope':{},'options':{'countries':[],'warehouses':[]}}
    monkeypatch.setattr(report,'_build',lambda *_:payload)
    cache.clear()
    if tenant_id is not None:cache.set(report._report_key(tenant_id,30,actor),payload,timeout=None)
    return payload,generated


@pytest.fixture(autouse=True)
def local_cache(settings):
    settings.INVENTORY_AGE_ASYNC_BUILD=False
    cache.clear()


@pytest.mark.parametrize('metric,expected',[('on_hand',220),('over180_units',60),('unknown_units',90),('slow_units',100)])
def test_metric_contributions_reconcile_with_card_sum(monkeypatch,metric,expected):
    tenant,*_=create_scope('drill-'+metric);actor=_reader(tenant);payload,_=setup_report(monkeypatch,tenant.pk,actor)
    query=client_for(actor).get(URL,{'drilldown_metric':metric,'page_size':20})
    assert query.status_code==200
    data=query.json()['data'];assert data['summary'][metric]==expected
    assert data['drilldown']['total_units']==expected
    assert sum(r['contribution_units'] for r in data['rows'])==expected
    assert data['drilldown']['matched_rows']==len(data['rows'])
    if metric=='slow_units':
        assert [r['key'] for r in data['rows']]==['a']
        assert data['drilldown']['unevaluated_rows']==1
    else:assert data['drilldown']['unevaluated_rows']==0
    assert 'contribution_units' not in payload['rows'][0]


def test_pagination_and_drilldown_csv_keep_kpi_total(monkeypatch):
    tenant,*_=create_scope('drill-page');actor=_reader(tenant);setup_report(monkeypatch,tenant.pk,actor)
    client=client_for(actor)
    page=client.get(URL,{'drilldown_metric':'on_hand','page_size':20,'page':2}).json()['data']
    assert page['summary']['on_hand']==220 and page['drilldown']['total_units']==220
    assert page['total']==4 and page['rows']==[]
    response=client.get(URL,{'drilldown_metric':'over180_units','export':'csv'})
    records=list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert records[0][:2]==['穿透指标','本项数量'] and len(records)==3
    assert records[1][0]=='库龄超180天'
    assert sum(int(r[1]) for r in records[1:])==60
    ordinary=client.get(URL,{'export':'csv'})
    columns=next(csv.reader(io.StringIO(ordinary.content.decode('utf-8-sig'))))
    assert columns[0]=='国家' and len(columns)==20


def test_expected_snapshot_mismatch_returns_409_before_rows_or_csv(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    tenant,*_=create_scope('drill-stale');actor=_reader(tenant);setup_report(monkeypatch,tenant.pk,actor)
    generated=cache.get(report._report_key(tenant.pk,30,actor))['generated_at']
    client=client_for(actor)
    for params in [{'drilldown_metric':'on_hand','expected_generated_at':'old'},
                   {'drilldown_metric':'on_hand','expected_generated_at':'old','export':'csv'}]:
        response=client.get(URL,params)
        assert response.status_code==409 and response.json()['code']=='REPORT_SNAPSHOT_CHANGED'
    ok=client.get(URL,{'drilldown_metric':'on_hand','expected_generated_at':generated})
    assert ok.status_code==200 and ok.json()['data']['drilldown']['total_units']==220


def test_metric_helper_uses_strict_boundaries_and_excludes_unknown_turnover():
    assert _metric_units(row('90',1,10,0,0,'available',90),'slow_units')==0
    assert _metric_units(row('91',1,10,0,0,'available',91),'slow_units')==10
    assert _metric_units(row('unknown',1,10,0,0,'unknown',None),'slow_units')==0
    assert _metric_units(row('no-sales',1,10,0,0,'no_sales',0),'slow_units')==0


def test_drilldown_respects_country_warehouse_and_search_filters(monkeypatch):
    tenant,*_=create_scope('drill-filters');actor=_reader(tenant);payload,_=setup_report(monkeypatch,tenant.pk,actor)
    payload['rows'].append({**row('foreign',1,900,900,0,'available',100),'country_code':'TH'})
    data=client_for(actor).get(URL,{'drilldown_metric':'over180_units','country_code':'PH','warehouse_id':1,'search':'OLD'}).json()['data']
    assert data['summary']['over180_units']==data['drilldown']['total_units']==20
    assert [r['key'] for r in data['rows']]==['a']


def test_configured_thresholds_reconcile_cached_batches_and_reject_old_configuration(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    tenant,*_=create_scope('threshold-config');actor=_reader(tenant);payload,generated=setup_report(monkeypatch,tenant.pk,actor)
    for r in payload['rows']:r['age']['batches']=[]
    payload['rows'][0]['age']['batches']=[{'age_days':120,'remaining_units':80},{'age_days':121,'remaining_units':20}]
    payload['rows'][1]['age']['batches']=[{'age_days':121,'remaining_units':50}]
    payload['rows'][1]['turnover']['days']=60
    payload['rows'][3]['age']['batches']=[{'age_days':200,'remaining_units':40}]
    cache.set(report._report_key(tenant.pk,30,actor),payload,timeout=None)
    config={'age_warning_days':120,'turnover_warning_days':60,'signature':'age:120:turnover:60','source':'inventory_settings'}
    monkeypatch.setattr(report,'_warning_config',lambda tenant_id:dict(config))
    client=client_for(actor);main=client.get(URL).json()['data']
    assert main['summary']['over180_units']==110
    assert main['summary']['slow_units']==100
    assert main['warning_config']['signature']==config['signature']
    query={'drilldown_metric':'over180_units','expected_generated_at':generated,'expected_config_signature':config['signature']}
    detail=client.get(URL,query).json()['data'];assert detail['drilldown']['total_units']==110
    csv_response=client.get(URL,{**query,'export':'csv'})
    records=list(csv.reader(io.StringIO(csv_response.content.decode('utf-8-sig'))))
    assert '超120天数量' in records[0]
    assert all(r[0]=='库龄超120天' for r in records[1:])
    assert sum(int(r[1]) for r in records[1:])==110
    assert payload['rows'][0]['age']['over180_units']==20
    config.update(age_warning_days=121,signature='age:121:turnover:60')
    for extra in ({},{'export':'csv'}):
        response=client.get(URL,{**query,**extra});assert response.status_code==409
        assert response.json()['code']=='REPORT_SNAPSHOT_CHANGED'
    assert client.get(URL).json()['data']['summary']['over180_units']==40


def test_settings_reader_uses_tenant_and_does_not_hide_schema_errors(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    from django.db import OperationalError
    class Query:
        def filter(self,**kwargs):assert kwargs=={'tenant_id':123};return self
        def values(self,*fields):assert set(fields)=={'age_warning_days','turnover_warning_days'};return self
        def first(self):return {'age_warning_days':120,'turnover_warning_days':60}
    class Model:objects=Query()
    monkeypatch.setattr(report.apps,'is_installed',lambda name:True)
    monkeypatch.setattr(report.apps,'get_model',lambda app,model:Model)
    assert report._warning_config(123)['signature']=='age:120:turnover:60'
    def missing_schema():raise OperationalError('missing table')
    monkeypatch.setattr(Model.objects,'first',missing_schema)
    with pytest.raises(OperationalError):report._warning_config(123)


def test_visible_export_columns_keep_contribution_and_omit_hidden_values(monkeypatch):
    tenant,*_=create_scope('export-selected');actor=_reader(tenant);payload,_=setup_report(monkeypatch,tenant.pk,actor)
    response=client_for(actor).get(URL,{'drilldown_metric':'on_hand','export':'csv','visible_columns':'identity,on_hand'})
    records=list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert len(records[0])==6
    assert records[0][:2]==['穿透指标','本项数量']
    assert '仓库' not in records[0]
    assert '货值成本' not in records[0] and '货值币种' not in records[0]
    assert client_for(actor).get(URL,{'visible_columns':'not_a_column'}).status_code==400
