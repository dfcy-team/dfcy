from decimal import Decimal
from apps.sales_management.inventory_age_chart import chart_data

def test_quantities_and_rounding():
 r={'on_hand':6,'age':{'batches':[{'age_days':d,'remaining_units':1} for d in [0,31,61,91,121]]},'stock_cost':{'amount':'0.03','currency':'CNY'}}
 data=chart_data([r]);assert sum(b['units'] for b in data['buckets'])==6
 assert sum(Decimal(b['value_rmb'] or 0) for b in data['buckets'])==Decimal('.03')
 assert all(Decimal(b['value_rmb'] or 0)>=0 for b in data['buckets'])
 assert data['buckets'][-1]['units']==1

def test_missing_foreign_zero():
 base={'on_hand':4,'age':{'batches':[]}}
 data=chart_data([{**base,'stock_cost':{}},{**base,'stock_cost':{'amount':'12','currency':'USD'}}])
 assert data['missing_cost_units']==4 and data['non_rmb_units']==4
 assert data['buckets'][-1]['value_rmb'] is None
 assert chart_data([{**base,'stock_cost':{'amount':'0','currency':'CNY'}}])['buckets'][-1]['value_rmb']=='0.00'


import pytest
@pytest.mark.django_db
def test_api_chart_full_scope_and_bucket_drill(monkeypatch,settings):
 from tests.test_inventory_age_drilldown import setup_report
 from tests.test_inventory_age_turnover import _reader,URL
 from tests.test_sales_management import create_scope,client_for
 from apps.sales_management import inventory_age_turnover as report
 from django.core.cache import cache
 settings.INVENTORY_AGE_ASYNC_BUILD=False
 tenant,*_=create_scope('chart-full');actor=_reader(tenant);payload,generated=setup_report(monkeypatch,tenant.pk)
 for row in payload['rows']:
  row['age']['batches']=[{'age_days':31,'remaining_units':row['on_hand']}]
  row['stock_cost']={'amount':str(row['on_hand']*2),'currency':'CNY'}
 cache.set(report._report_key(tenant.pk,30,actor),payload,timeout=None)
 client=client_for(actor);main=client.get(URL).json()['data'];band=main['age_chart']['buckets'][1]
 assert band['units']==220 and Decimal(band['value_rmb'])==440
 query={'age_bucket':'31_60','expected_generated_at':generated,'expected_config_signature':main['warning_config']['signature']}
 detail=client.get(URL,query).json()['data'];assert detail['drilldown']['total_units']==220
 assert sum(r['contribution_units'] for r in detail['rows'])==220
 assert sum(Decimal(r['contribution_value_rmb']) for r in detail['rows'])==440
 assert client.get(URL,{**query,'export':'csv'}).status_code==200
 assert client.get(URL,{**query,'expected_generated_at':'old'}).status_code==409
