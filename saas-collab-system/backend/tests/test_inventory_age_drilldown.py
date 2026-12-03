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


def setup_report(monkeypatch,tenant_id=None):
    from apps.sales_management import inventory_age_turnover as report
    generated=timezone.now().isoformat()
    rows=[row('a',1,100,20,10,'available',91),row('b',2,50,0,50,'available',90),
          row('c',3,30,0,30,'unknown',None),row('d',4,40,40,0,'no_sales',0)]
    payload={'rows':rows,'excluded':[],'issues':[],'as_of':generated,'data_as_of':generated,'generated_at':generated,
       'notice':'notice','scope':{},'options':{'countries':[],'warehouses':[]}}
    monkeypatch.setattr(report,'_build',lambda *_:payload)
    cache.clear()
    if tenant_id is not None:cache.set(report._report_key(tenant_id,30),payload,timeout=None)
    return payload,generated


@pytest.fixture(autouse=True)
def local_cache(settings):
    settings.INVENTORY_AGE_ASYNC_BUILD=False
    cache.clear()


@pytest.mark.parametrize('metric,expected',[('on_hand',220),('over180_units',60),('unknown_units',90),('slow_units',100)])
def test_metric_contributions_reconcile_with_card_sum(monkeypatch,metric,expected):
    tenant,*_=create_scope('drill-'+metric);actor=_reader(tenant);payload,_=setup_report(monkeypatch,tenant.pk)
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
    tenant,*_=create_scope('drill-page');actor=_reader(tenant);setup_report(monkeypatch,tenant.pk)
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
    assert columns[0]=='国家' and len(columns)==16


def test_expected_snapshot_mismatch_returns_409_before_rows_or_csv(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    tenant,*_=create_scope('drill-stale');actor=_reader(tenant);setup_report(monkeypatch,tenant.pk)
    generated=cache.get(report._report_key(tenant.pk,30))['generated_at']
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
    tenant,*_=create_scope('drill-filters');actor=_reader(tenant);payload,_=setup_report(monkeypatch,tenant.pk)
    payload['rows'].append({**row('foreign',1,900,900,0,'available',100),'country_code':'TH'})
    data=client_for(actor).get(URL,{'drilldown_metric':'over180_units','country_code':'PH','warehouse_id':1,'search':'OLD'}).json()['data']
    assert data['summary']['over180_units']==data['drilldown']['total_units']==20
    assert [r['key'] for r in data['rows']]==['a']
