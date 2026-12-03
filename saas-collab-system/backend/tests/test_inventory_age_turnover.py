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
def clear_report_cache():
    cache.clear()


def _reader(tenant, name="age-reader"):
    actor = user_for(tenant, name)
    grant(actor, "menu.sales_management.inventory_age_turnover.view")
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
    # must produce unknown metrics rather than a fabricated zero-sales result.
    def no_sales(*args, **kwargs):
        windows = args[3]
        return {n: {"coverage_complete": False, "unmapped": False,
                    "bundle_composition_unverified": False, "unmapped_refunds": False,
                    "bundle_sales_by_sku": {}, "units_by_sku": {}, "refund_units": {}, "stores": []}
                for n in windows}
    monkeypatch.setattr(report, "sales_windows", no_sales)
    response = client_for(actor).get(URL)
    assert response.status_code == 200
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

    metric = turnover_metrics(10, 0, 30, 29, sales_complete=True)
    assert metric["status"] == "insufficient_data"
    assert metric["days"] is None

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
        return {n:{'coverage_complete':True,'unmapped':False,'bundle_composition_unverified':False,'bundle_refunds_unverified':False,'unmapped_refunds':False,'bundle_sales_by_sku':{},'units_by_sku':{x.pk:150,y.pk:30},'refund_units':{},'stores':[{'id':store.pk}]} for n in windows}
    monkeypatch.setattr(report,'sales_windows',observations)
    data=client_for(actor).get(URL).json()['data']
    row=next(r for r in data['rows'] if r['sku_id']==x.pk)
    assert row['turnover']['status']=='available' and row['turnover']['days']==6
    assert row['forecast']['status']=='insufficient_data'


def test_unattributed_bundle_returns_prevent_false_net_metrics():
    from apps.sales_management.inventory_age_turnover import _sales_safe
    window={'coverage_complete':True,'unmapped':False,'bundle_composition_unverified':False,'bundle_sales_by_sku':{},'bundle_refunds_unverified':True}
    assert not _sales_safe(window,123)
