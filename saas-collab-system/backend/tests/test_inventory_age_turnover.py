import csv
import io

import pytest
from django.core.cache import cache

from apps.commerce.models import InventorySnapshot
from apps.masterdata.models import CountrySiteMaster
from apps.products.models import ProductSKU, ProductSPU
from tests.test_cloud583_complete_inventory_reads import _complete_run, _snapshot
from tests.test_sales_management import NOW, client_for, create_scope, grant, user_for


pytestmark = pytest.mark.django_db
URL = "/api/internal/commerce/inventory/age-turnover/"


@pytest.fixture(autouse=True)
def clear_report_cache(settings):
    settings.INVENTORY_AGE_ASYNC_BUILD = False
    # These fixtures intentionally exercise the legacy InventorySnapshot path.
    # Public-source behavior has separate tests and stays enabled there.
    settings.INVENTORY_AGE_PUBLIC_SOURCE = False
    cache.clear()


def _reader(tenant, name="age-reader"):
    actor = user_for(tenant, name)
    grant(actor, "menu.sales_management.inventory_age_turnover.view")
    # Match migration 0057 even when using the fast schema-only test database.
    from apps.permissions.models import Permission
    Permission.objects.filter(code="menu.sales_management.inventory_age_turnover.view").update(
        permission_type=Permission.PermissionType.MENU)
    return actor


def _sku(tenant, code, *, legacy="", name="Item", inventory_type="physical"):
    spu = ProductSPU.objects.create(tenant=tenant, spu_code=f"SPU-{code}", product_name=name)
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=code,
                                    legacy_sku_code=legacy, product_name=name,
                                    inventory_type=inventory_type)
    return sku


def test_current_snapshot_and_virtual_inventory_are_separated(monkeypatch, settings):
    from apps.sales_management import inventory_age_turnover as report

    settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED = True
    tenant, _, _, warehouse = create_scope("age-current")
    actor = _reader(tenant)
    CountrySiteMaster.objects.create(tenant=tenant, code="age-ph", name="Philippines",
                                     country_code="PH", timezone="Asia/Manila")
    real = _sku(tenant, "AGE-REAL")
    virtual = _sku(tenant, "AGE-VIRTUAL", inventory_type="virtual")
    run = _complete_run(tenant, warehouse, actor, "age-current", NOW)
    _snapshot(tenant, warehouse, run, real.sku_code, available=4, on_hand=6, internal_sku=real)
    _snapshot(tenant, warehouse, run, virtual.sku_code, available=9, on_hand=9, internal_sku=virtual)
    # Avoid constructing historical commerce facts; these explicit incomplete windows
    # expose recorded daily sales as zero while missing historical inventory keeps turnover unknown.
    def no_sales(*args, **kwargs):
        windows = args[3]
        return {n: {"coverage_complete": False, "unmapped": False,
                    "bundle_composition_unverified": False, "unmapped_refunds": False,
                    "bundle_sales_by_sku": {}, "units_by_sku": {}, "refund_units": {}, "stores": []}
                for n in windows}
    monkeypatch.setattr(report, "sales_windows", no_sales)
    response = client_for(actor).get(URL)
    assert response.status_code == 200, response.json()
    data = response.json()["data"]
    assert [(row["sku_code"], row["on_hand"], row["available"]) for row in data["rows"]] == [(real.sku_code, 6, 4)]
    assert data["summary"]["on_hand"] == 6
    assert data["summary"]["excluded_units"] == 9
    assert data["rows"][0]["age"]["unknown_units"] == 6
    assert data["rows"][0]["turnover"]["days"] is None


def test_no_inventory_permission_is_denied():
    tenant, _, _, _ = create_scope("age-no-permission")
    actor = user_for(tenant, "age-no-permission-reader")
    response = client_for(actor).get(URL)
    assert response.status_code == 403


def test_business_inventory_permission_without_menu_is_denied():
    tenant, _, _, _ = create_scope("age-no-menu-permission")
    actor = user_for(tenant, "age-no-menu-reader")
    grant(actor, "sales_management.view")
    response = client_for(actor).get(URL)
    assert response.status_code == 403


def test_menu_permission_is_sufficient_without_business_scopes():
    tenant, _, _, _ = create_scope("age-menu-only")
    actor = _reader(tenant, "age-menu-only-reader")
    # Menu access is intentionally independent from inventory, SKU and procurement scopes.
    actor.user_roles.first().role.data_scopes.all().delete()
    response = client_for(actor).get(URL)
    assert response.status_code == 200


def test_cross_tenant_inventory_is_not_returned(monkeypatch, settings):
    from apps.sales_management import inventory_age_turnover as report

    settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED = True
    tenant, _, _, warehouse = create_scope("age-tenant-visible")
    actor = _reader(tenant)
    sku = _sku(tenant, "AGE-TENANT")
    run = _complete_run(tenant, warehouse, actor, "age-tenant", NOW)
    _snapshot(tenant, warehouse, run, sku.sku_code, available=2, on_hand=2, internal_sku=sku)
    foreign, _, _, foreign_wh = create_scope("age-tenant-foreign")
    foreign_actor = user_for(foreign, "age-tenant-foreign-reader")
    foreign_sku = _sku(foreign, "AGE-FOREIGN")
    foreign_run = _complete_run(foreign, foreign_wh, foreign_actor, "age-foreign", NOW)
    _snapshot(foreign, foreign_wh, foreign_run, foreign_sku.sku_code, available=80, on_hand=80, internal_sku=foreign_sku)
    monkeypatch.setattr(report, "sales_windows", lambda *args, windows, **kwargs: {
        n: {"coverage_complete": False, "unmapped": False, "bundle_composition_unverified": False,
            "unmapped_refunds": False, "bundle_sales_by_sku": {}, "units_by_sku": {},
            "refund_units": {}, "stores": []} for n in windows})
    response = client_for(actor).get(URL)
    assert response.status_code == 200
    assert [r["sku_code"] for r in response.json()["data"]["rows"]] == [sku.sku_code]
    assert response.json()["data"]["summary"]["on_hand"] == 2


def test_export_applies_search_and_escapes_formula_cells(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report

    tenant, _, _, _ = create_scope("age-export")
    actor = _reader(tenant)
    row = {"key": "1", "sku_id": 1, "sku_code": "=1+1", "legacy_sku_code": "", "product_name": "keep",
           "image_url": "", "country_code": "PH", "warehouse_id": 1, "warehouse_name": "=cmd",
           "on_hand": 3, "available": 2, "snapshot_at": "2026-08-17T08:00:00+00:00",
           "age": {"average_days": None, "oldest_days": None, "over180_units": 0, "unknown_units": 3},
           "turnover": {"days": None, "status": "unknown"}, "forecast": {"days": None, "status": "unknown"}}
    monkeypatch.setattr(report, "_build", lambda *_: {"rows": [row], "excluded": [], "issues": [],
        "as_of": "2026-08-17", "notice": "notice", "scope": {}, "options": {"countries": [], "warehouses": []}})
    response = client_for(actor).get(URL, {"search": "keep", "export": "csv"})
    assert response.status_code == 200
    records = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(records) == 2
    assert records[1][1] == "'=cmd" and records[1][3] == "'=1+1"
    filtered = client_for(actor).get(URL, {"search": "absent", "export": "csv"})
    assert len(list(csv.reader(io.StringIO(filtered.content.decode("utf-8-sig"))))) == 1


def test_query_validation_rejects_invalid_age_range():
    tenant, _, _, _ = create_scope("age-invalid-range")
    actor = _reader(tenant)
    response = client_for(actor).get(URL, {"age_min": 20, "age_max": 10})
    assert response.status_code == 400


def test_warehouse_filter_does_not_change_country_forecast(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report

    tenant, _, _, _ = create_scope("age-country-metric-filter")
    actor = _reader(tenant)
    base = {"key": "1", "sku_id": 1, "sku_code": "SKU", "legacy_sku_code": "", "product_name": "Item",
            "image_url": "", "country_code": "PH", "on_hand": 5, "available": 4,
            "snapshot_at": "2026-08-17T08:00:00+00:00", "age": {"average_days": None, "oldest_days": None,
            "over180_units": 0, "unknown_units": 5}, "turnover": {"days": None, "status": "unknown"},
            "forecast": {"days": 12, "status": "available", "scope": "country"}}
    rows = [{**base, "key": str(i), "warehouse_id": i, "warehouse_name": f"WH{i}"} for i in (1, 2)]
    monkeypatch.setattr(report, "_build", lambda *_: {"rows": rows, "excluded": [], "issues": [],
        "as_of": "2026-08-17", "notice": "notice", "scope": {"turnover": "country"},
        "options": {"countries": [], "warehouses": []}})
    api = client_for(actor)
    unfiltered = api.get(URL).json()["data"]["rows"]
    filtered = api.get(URL, {"warehouse_id": 1}).json()["data"]["rows"]
    assert [row["forecast"]["days"] for row in unfiltered] == [12, 12]
    assert len(filtered) == 1 and filtered[0]["forecast"]["days"] == 12


def test_historical_missing_days_do_not_become_zero_turnover():
    from apps.sales_management.inventory_age_math import turnover_metrics

    # Registered partial-coverage math retains an estimate and discloses the gap.
    metric = turnover_metrics(10, 5, 30, 29, sales_complete=True)
    assert metric["status"] == "partial"
    assert metric["coverage_complete"] is False
    assert metric["days"] == 60
    incomplete_sales = turnover_metrics(10, 0, 30, 29, sales_complete=False)
    assert incomplete_sales["status"] == "insufficient_data"
    assert incomplete_sales["days"] is None

def test_historical_country_stock_includes_warehouse_missing_current_sku():
    from datetime import timedelta
    from types import SimpleNamespace
    from apps.masterdata.models import WarehouseMaster
    from apps.sales_management.inventory_age_turnover import _daily_inventory
    tenant, _, _, warehouse = create_scope('age-historical-country')
    actor = _reader(tenant, 'age-historical-country-reader')
    second = WarehouseMaster.objects.create(tenant=tenant, code='age-historic-second', name='Second', country_code='PH')
    sku = _sku(tenant, 'AGE-HISTORICAL-COUNTRY')
    for offset in (1,2):
        for wh, units in [(warehouse,10),(second,20)]:
            run = _complete_run(tenant,wh,actor,f'age-hist-{offset}-{wh.pk}',NOW-timedelta(days=offset))
            _snapshot(tenant,wh,run,sku.sku_code,available=units,internal_sku=sku)
    # B has no current SKU row; its historical 20 units still belong to the national denominator.
    current=[{'country_code':'PH','sku_id':sku.pk,'warehouse_id':warehouse.pk}]
    result=_daily_inventory(actor,{'PH':SimpleNamespace(timezone='Asia/Manila')},current,2,NOW)
    assert result[('PH',sku.pk)]=={'average':30.0,'covered_days':2}


def test_api_returns_complete_response_envelope(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    tenant, _, _, _ = create_scope('age-envelope')
    actor = _reader(tenant, 'age-envelope-reader')
    monkeypatch.setattr(report,'_build',lambda *_:{'rows':[],'excluded':[],'options':{},'notice':'','as_of':str(NOW),'scope':{}})
    response=client_for(actor).get(URL)
    data=response.json()
    assert data['success'] is True and data['code']=='OK' and data['message']=='success'


def test_unknown_sales_windows_are_not_fabricated_zero():
    from apps.sales_management.inventory_age_math import forecast_metrics
    result=forecast_metrics(20,{'7':None,'15':None,'30':None},complete=False)
    assert result['status']=='insufficient_data'
    assert all(value is None for value in result['windows'].values())

def test_current_missing_sku_only_blocks_forecast_not_complete_history(monkeypatch):
    from datetime import timedelta
    from apps.masterdata.models import WarehouseMaster
    from apps.sales_management import inventory_age_turnover as report
    tenant, _, store, warehouse = create_scope('age-current-vs-history')
    actor=_reader(tenant,'age-current-vs-history-reader')
    CountrySiteMaster.objects.create(tenant=tenant,code='age-history-ph',name='PH',country_code='PH',timezone='Asia/Manila')
    other=WarehouseMaster.objects.create(tenant=tenant,code='age-other-now',name='Other',country_code='PH')
    x=_sku(tenant,'AGE-X-HISTORY');y=_sku(tenant,'AGE-Y-NOW')
    for wh,sku in [(warehouse,x),(other,y)]:
        run=_complete_run(tenant,wh,actor,f'age-current-{wh.pk}',NOW)
        _snapshot(tenant,wh,run,sku.sku_code,available=10,on_hand=10,internal_sku=sku)
    monkeypatch.setattr(report.timezone,'now',lambda:NOW)
    monkeypatch.setattr(report,'_daily_inventory',lambda *args:{('PH',x.pk):{'average':30,'covered_days':30},('PH',y.pk):{'average':20,'covered_days':30}})
    def observations(actor,country,ids,windows,**kwargs):
        return {n:{'coverage_complete':True,'unmapped':False,'bundle_composition_unverified':False,'bundle_refunds_unverified':False,'unmapped_refunds':False,'bundle_sales_by_sku':{},'units_by_sku':{x.pk:150,y.pk:30},'fulfilled_units_by_sku':{x.pk:150,y.pk:30},'fulfilled_bundle_sales_by_sku':{},'unmapped_fulfilled':False,'fulfilled_bundle_composition_unverified':False,'refund_units':{},'stores':[{'id':store.pk}]} for n in windows}
    monkeypatch.setattr(report,'sales_windows',observations)
    data=client_for(actor).get(URL).json()['data']
    row=next(r for r in data['rows'] if r['sku_id']==x.pk)
    assert row['turnover']['status']=='available' and row['turnover']['days']==6
    assert row['forecast']['status']=='insufficient_data'


def test_sales_quality_flags_do_not_suppress_known_net_units():
    from apps.sales_management.inventory_age_turnover import _known_net_sales
    window={'coverage_complete':False,'unmapped':True,'bundle_composition_unverified':True,
            'bundle_sales_by_sku':{123:10},'bundle_refunds_unverified':True,
            'units_by_sku':{123:40},'refund_units':{123:7}}
    assert _known_net_sales(window,123)==33
    assert _known_net_sales(window,456)==0


@pytest.mark.parametrize('period',[30,90])
@pytest.mark.parametrize('inventory_complete',[True,False])
def test_recorded_daily_sales_ignore_noise_even_when_inventory_incomplete(monkeypatch,period,inventory_complete):
    from apps.sales_management import inventory_age_turnover as report
    tenant,_,store,warehouse=create_scope(f'age-recorded-{period}-{inventory_complete}')
    actor=_reader(tenant,f'age-recorded-reader-{period}-{inventory_complete}')
    CountrySiteMaster.objects.create(tenant=tenant,code='recorded-ph',name='PH',country_code='PH',timezone='Asia/Manila')
    sku=_sku(tenant,'RECORDED-SALES')
    run=_complete_run(tenant,warehouse,actor,'recorded-now',NOW)
    _snapshot(tenant,warehouse,run,sku.sku_code,available=100,on_hand=100,internal_sku=sku)
    monkeypatch.setattr(report.timezone,'now',lambda:NOW)
    monkeypatch.setattr(report,'_daily_inventory',lambda *args:{('PH',sku.pk):{
        'average':90 if inventory_complete else None,'covered_days':period if inventory_complete else 2}})
    def observations(actor,country,ids,windows,**kwargs):
        result={}
        for n in windows:
            raw={7:28,15:60,30:150,90:450}[n]
            result[n]={'coverage_complete':False,'unmapped':True,'bundle_composition_unverified':True,
                'unmapped_refunds':True,'bundle_refunds_unverified':True,'bundle_sales_by_sku':{sku.pk:5},
                'units_by_sku':{sku.pk:raw},'fulfilled_units_by_sku':{sku.pk:n*4},
                'fulfilled_bundle_sales_by_sku':{sku.pk:5},'unmapped_fulfilled':True,
                'fulfilled_bundle_composition_unverified':True,'refund_units':{sku.pk:n},'stores':[{'id':store.pk}]}
        return result
    monkeypatch.setattr(report,'sales_windows',observations)
    response=client_for(actor).get(URL,{'days':period})
    assert response.status_code==200
    data=response.json()['data'];row=data['rows'][0]
    assert row['turnover']['daily_sales']==3
    assert row['turnover']['net_sales_units']==3*period
    assert row['turnover']['days']==(30 if inventory_complete else None)
    assert row['forecast']['windows']=={'7':21,'15':45,'30':120}
    assert row['forecast']['weighted_daily_sales']==3.2
    assert row['forecast']['days']==31.25
    assert row['forecast']['issues']==[]
    assert '按已有销售与退货记录计算' in data['notice']
    assert all('SKU未映射' not in issue for issue in row['turnover']['issues'])


def test_report_lease_mutations_are_token_guarded(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    key='lease-regression';lock=key+':building'
    cache.set(lock,'new-token',timeout=60)
    assert report._lease_publish(cache,lock,key,key+':error','old-token',{'rows':['stale']}) is False
    assert report._lease_delete(cache,lock,'old-token') is False
    assert report._lease_renew(cache,lock,'old-token') is False
    assert cache.get(lock)=='new-token' and cache.get(key) is None
    assert report._lease_publish(cache,lock,key,key+':error','new-token',{'rows':['fresh']}) is True
    assert report._lease_delete(cache,lock,'old-token') is False
    assert cache.get(lock)=='new-token' and cache.get(key)=={'rows':['fresh']}


def test_shared_report_redis_uses_short_socket_timeouts(monkeypatch,settings):
    from apps.sales_management import inventory_age_turnover as report
    captured={}
    class FakeRedisCache:
        def __init__(self,servers,params):captured.update(servers=servers,params=params)
    settings.INVENTORY_AGE_ASYNC_BUILD=True
    settings.CACHES={'default':{'BACKEND':'django.core.cache.backends.locmem.LocMemCache'}}
    settings.CELERY_BROKER_URL='redis://cache.invalid:6379/0'
    monkeypatch.setattr(report,'_shared_report_cache',None)
    monkeypatch.setattr(report,'RedisCache',FakeRedisCache)
    report._get_report_cache()
    assert captured['params']['OPTIONS']=={'socket_connect_timeout':0.35,'socket_timeout':0.35}


def test_report_executor_rejects_when_both_slots_are_busy(monkeypatch):
    from apps.sales_management import inventory_age_turnover as report
    class Full:
        def acquire(self,blocking=False):return False
    class MustNotSubmit:
        def submit(self,*args):raise AssertionError('executor must not queue another report')
    monkeypatch.setattr(report,'_REPORT_SLOTS',Full())
    monkeypatch.setattr(report,'_REPORT_EXECUTOR',MustNotSubmit())
    with pytest.raises(RuntimeError,match='report_build_slots_full'):
        report._start_build(type('Actor',(),{'pk':1,'tenant_id':1})(),30,'k','t')


def test_cold_report_returns_pending_and_reuses_one_build(monkeypatch,settings):
    from apps.sales_management import inventory_age_turnover as report
    tenant,_,_,_=create_scope('age-async');actor=_reader(tenant,'age-async-reader')
    settings.INVENTORY_AGE_ASYNC_BUILD=True
    monkeypatch.setattr(report,'_get_report_cache',lambda:cache)
    calls=[]
    monkeypatch.setattr(report,'_start_build',lambda *args:calls.append(args))
    monkeypatch.setattr(report,'_build',lambda *_: (_ for _ in ()).throw(AssertionError('must not block request')))
    client=client_for(actor)
    first=client.get(URL);second=client.get(URL)
    assert first.status_code==second.status_code==202
    assert first.json()['data']['pending'] is True and len(calls)==1
    key=calls[0][2]
    cache.set(key,{'rows':[],'excluded':[],'options':{},'notice':'','as_of':str(NOW),'scope':{}},120)
    ready=client.get(URL)
    assert ready.status_code==200 and ready.json()['code']=='OK'


def test_shared_cache_failure_does_not_start_blocking_fallback(monkeypatch,settings):
    from apps.sales_management import inventory_age_turnover as report
    tenant,_,_,_=create_scope('age-async-no-cache');actor=_reader(tenant,'age-async-cache-reader')
    settings.INVENTORY_AGE_ASYNC_BUILD=True
    monkeypatch.setattr(report,'_get_report_cache',lambda: (_ for _ in ()).throw(RuntimeError('unavailable')))
    response=client_for(actor).get(URL)
    assert response.status_code==503 and response.json()['code']=='REPORT_CACHE_UNAVAILABLE'

from tests.test_bundle_replenishment import bundle_facts


@pytest.mark.parametrize('days',[30,90])
def test_one_scan_preserves_forecast_and_fulfilled_bundle_observations(bundle_facts,days):
    from apps.commerce.inventory_sales import sales_windows
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    f=bundle_facts
    grant(f['actor'],'menu.sales_management.inventory_age_turnover.view')
    from apps.permissions.models import Permission
    Permission.objects.filter(code='menu.sales_management.inventory_age_turnover.view').update(permission_type='menu')
    f['bundle_sale']('age-fulfilled-bundle',quantity=2)
    confirmed=f['bundle_sale']('age-confirmed-bundle',quantity=3,snapshot='invalid')
    confirmed.normalized_status='confirmed';confirmed.save()
    sku_ids=[f['sku'].pk,f['other'].pk,f['bundle'].pk]
    kwargs={'tenant_scope_permission':'menu.sales_management.inventory_age_turnover.view'}
    with CaptureQueriesContext(connection) as combined_queries:
        combined=sales_windows(f['actor'],f['country'],sku_ids,tuple(sorted({7,15,30,days})),include_fulfilled=True,**kwargs)
    with CaptureQueriesContext(connection) as separate_queries:
        forecast=sales_windows(f['actor'],f['country'],sku_ids,(7,15,30),**kwargs)
        historic=sales_windows(f['actor'],f['country'],sku_ids,(days,),order_statuses=('fulfilled','completed'),**kwargs)
    assert len(combined_queries)<len(separate_queries)
    for window_days in (7,15,30):
        assert dict(combined[window_days]['units_by_sku'])==dict(forecast[window_days]['units_by_sku'])
        assert dict(combined[window_days]['refund_units'])==dict(forecast[window_days]['refund_units'])
    assert dict(combined[days]['fulfilled_units_by_sku'])==dict(historic[days]['units_by_sku'])
    assert combined[days]['fulfilled_bundle_composition_unverified']==historic[days]['bundle_composition_unverified']
    assert combined[days]['bundle_composition_unverified'] is True

from tests.test_supply_chain_v2_foundation import world


def test_receipt_projection_aggregates_same_sku_without_model_fanout(world):
    from apps.supply_chain import logistics
    from tests.test_supply_chain_v2_logistics import setup,client,create,arrive,generate,checked
    from apps.sales_management.inventory_age_turnover import _receipt_batches
    buyer,shipment,_,carrier,warehouse=setup(world)
    api=client(buyer);batch,_=create(api,[shipment],carrier);batch=arrive(api,batch)
    inbound=generate(api,batch,warehouse);ready,_=checked(api,inbound)
    confirmed=logistics.confirm_inbound(buyer,inbound['id'],{'expected_version':ready['version']},'age-confirm-receipt')
    result,issues=_receipt_batches(buyer,[{'warehouse_id':warehouse.pk,'sku_id':world['sku'].pk}])
    assert not issues
    batches=result[(warehouse.pk,world['sku'].pk)]
    assert len(batches)==1 and batches[0]['inbound_id']==confirmed.pk
    assert batches[0]['received_units']==sum(line['received_quantity'] for line in ready['lines'])
    assert batches[0]['inbound_at'] and batches[0]['inbound_date']
