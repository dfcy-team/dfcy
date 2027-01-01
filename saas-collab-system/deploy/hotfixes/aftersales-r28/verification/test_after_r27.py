import pytest
from tests.test_order_aftersales import case_data
from tests.test_aftersales_actions import BASE, client_for, example

pytestmark = pytest.mark.django_db


def test_only_confirmed_skipped(case_data):
    user, _, order, case = case_data
    api = client_for(user)
    def count(**kw):
        return api.get(BASE, dict(unified=1, **kw)).json()['data']['count']
    case.requires_return = False
    case.return_status = 'not_required'
    case.save()
    assert count(hide_exempt=1) == 0
    assert count() == 1
    assert api.get(BASE, dict(facets=1, unified=1, hide_exempt=1)).json()['data']['facets'] == {}
    case.requires_return = None
    case.return_status = 'unknown'
    case.save()
    assert count(hide_exempt=1, stock_group='unknown') == 1
    case.delete()
    assert count(hide_exempt=1) == 1


def test_refund_not_hidden(example):
    user, _, refund, _ = example
    refund.requires_physical_return = False
    refund.save()
    assert client_for(user).get(BASE, dict(hide_exempt=1)).json()['data']['count'] == 1

def test_platform_time(example):
    user, order, refund, _ = example
    refund.raw_status='REQUESTED'
    refund.save()
    ctx = {'updated':refund.updated_at_utc.isoformat(), 'response_deadline':'2026-11-11T08:00:00+00:00'}
    order.source_details={'return_contexts':{'R1':ctx}}
    order.save()
    api=client_for(user)
    q=dict(date_type='platform', date_from='2026-11-11', date_to='2026-11-11', sort='platform')
    assert api.get(BASE,q).json()['data']['count']==1
    ctx['updated']='2020-01-01T00:00:00+00:00'
    order.save()
    assert api.get(BASE,q).json()['data']['count']==0
    assert api.get(BASE,dict(sort='platform')).json()['data']['count']==1


def test_group_slots():
    from apps.sales_management.aftersales_clients import dispute_files
    g=dict(module_index=0,is_required=True)
    assert dispute_files([g], {'proofs':{'0_2':'b','0':'a'}})==[(g,'a'),(g,'b')]
    for key in ('0_3','0_6','9','0_1'):
        with pytest.raises(ValueError):
            dispute_files([g],{'proofs':{'0':'a',key:'b'}})


def test_outbound_proof(case_data):
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, warehouse, order, case = case_data
    lookup=OrderWarehouseLookup.objects.create(order=order, warehouse=warehouse, status='matched',
        snapshot={'packages':[{'tracking_number':'not-proof'}]})
    api=client_for(user)
    q=dict(dispatch_warehouse=warehouse.pk)
    assert api.get(BASE,q).json()['data']['count']==0
    lookup.snapshot={'packages':[{}, {'shipped_at_utc':'2026-01-01T00:00:00Z'}]}
    lookup.save()
    assert api.get(BASE,q).json()['data']['count']==1
