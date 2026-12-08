import pytest
from apps.sales_management.inventory_age_math import turnover_metrics
from apps.sales_management.inventory_age_cache_reading import _report_key
from apps.sales_management.inventory_dashboard_precomputed_api import _platform_inventory_stores
from tests.test_inventory_age_turnover import _reader
from tests.test_sales_management import create_scope
pytestmark=pytest.mark.django_db

def test_superuser_revocation_changes_cache_key(settings):
    tenant,*_=create_scope('cache-super');actor=_reader(tenant,'cache-super-reader')
    actor.is_superuser=True;actor.save()
    before=_report_key(tenant.pk,30,actor)
    actor.is_superuser=False;actor.save()
    assert _report_key(tenant.pk,30,actor)!=before

def test_bare_menu_does_not_reveal_platform_stores():
    tenant,*_=create_scope('bare-platform');actor=_reader(tenant,'bare-platform-reader')
    assert _platform_inventory_stores(actor,{},[])==[]

def test_partial_coverage_retains_computed_value_and_provenance():
    row=turnover_metrics(100,30,30,29)
    assert row['status']=='partial' and row['days']==100
    assert row['covered_days']==29 and row['expected_days']==30 and row['coverage_complete'] is False
    assert turnover_metrics(100,30,30,30)['status']=='available'
    assert turnover_metrics(100,30,30,0)['days'] is None


def test_actual_public_read_flag_and_tenant_policy(settings,monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from apps.sales_management import inventory_age_public_source as source
    from apps.commerce.published_inventory_models import InventoryPublishedBatch
    monkeypatch.setattr(source.WarehouseMaster.objects,'filter',lambda **kw:[SimpleNamespace(pk=10)])
    providers=Mock();providers.values_list.return_value=[]
    monkeypatch.setattr(InventoryPublishedBatch.objects,'filter',lambda **kw:providers)
    monkeypatch.setattr(source,'_menu_inventory_scope',lambda *args: ({(10,'test')},[]))
    settings.INVENTORY_AGE_PUBLIC_SOURCE=True
    settings.INVENTORY_AGE_PUBLIC_SOURCE_TENANT_IDS=[2]
    assert source.enabled_for(2) and not source.enabled_for(1)
    rows,meta=source.current_rows(SimpleNamespace(tenant_id=1),None)
    assert rows==[] and meta['reason']=='scoped_public_source_disabled'
    settings.INVENTORY_AGE_PUBLIC_SOURCE=False
    assert source.source_generation(2,canonical=True)=='legacy-v1'
