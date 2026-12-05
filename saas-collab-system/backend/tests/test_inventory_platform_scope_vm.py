import pytest
from apps.commerce.models import InventorySnapshot, SalesOrderItem
from apps.masterdata.models import PlatformMaster, CountrySiteMaster
from apps.permissions.models import Permission, DataScope, UserRole
from apps.products.models import ProductSPU, ProductSKU
from apps.sales_management.inventory_dashboard_dimensions import _platform_sales_scope, platform_operations
from tests.test_sales_management import create_scope, create_order, grant, user_for

pytestmark = pytest.mark.django_db


def menu_scope(actor, config):
    code = 'menu.sales_management.inventory_workbench.view'
    grant(actor, code, DataScope.ScopeType.CUSTOM, config)
    permission = Permission.objects.get(code=code)
    permission.permission_type = 'menu'
    permission.metadata = {'action_codes': ['sales_management.view'], 'status': 'active'}
    permission.save()


def test_menu_only_sales_scope_keeps_region_and_sku_conjunction_and_hides_platforms():
    tenant, platform, store, _ = create_scope('platform-scope-vm')
    actor = user_for(tenant, 'platform-scope-menu')
    spu = ProductSPU.objects.create(tenant=tenant, spu_code='PLATFORM-SPU', product_name='Scope')
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code='PLATFORM-SKU')
    visible = create_order(tenant, store, 'platform-visible')
    hidden = create_order(tenant, store, 'platform-hidden')
    wrong_region = create_order(tenant, store, 'platform-wrong-region')
    SalesOrderItem.objects.filter(sales_order=visible).update(internal_sku=sku)
    SalesOrderItem.objects.filter(sales_order=wrong_region).update(internal_sku=sku)
    wrong_region.region = 'MY'
    wrong_region.save(update_fields=['region'])
    PlatformMaster.objects.create(tenant=tenant, code='platform-hidden-meta', name='Hidden platform', platform_type='lazada')
    menu_scope(actor, {'regions': ['PH'], 'sku_ids': [sku.pk]})
    rows, omitted = _platform_sales_scope(actor, SalesOrderItem.objects.filter(sales_order__tenant=tenant))
    assert list(rows.values_list('sales_order_id', flat=True)) == [visible.pk]
    assert not omitted
    result = platform_operations(tenant.pk, InventorySnapshot.objects.none(),
        start='2026-08-01', end='2026-08-31', actor=actor)
    assert [p['platform_id'] for p in result['results']] == [platform.pk]
    assert result['results'][0]['order_count'] == 1
    assert result['results'][0]['units'] == 2
    from rest_framework.exceptions import ValidationError
    errors = []
    for selected in ('platform-hidden-meta', 'platform-does-not-exist'):
        with pytest.raises(ValidationError) as denied:
            platform_operations(tenant.pk, InventorySnapshot.objects.none(), platform=selected,
                start='2026-08-01', end='2026-08-31', actor=actor)
        errors.append(denied.value.detail)
    assert errors[0] == errors[1]


def test_site_ids_are_resolved_and_unmappable_warehouse_branch_is_not_broadened():
    tenant, _, store, warehouse = create_scope('platform-site-vm')
    actor = user_for(tenant, 'platform-site-menu')
    country = CountrySiteMaster.objects.create(tenant=tenant, code='platform-ph', name='PH', country_code='PH')
    order = create_order(tenant, store, 'platform-site')
    menu_scope(actor, {'site_ids': [country.pk]})
    items = SalesOrderItem.objects.filter(sales_order__tenant=tenant)
    rows, omitted = _platform_sales_scope(actor, items)
    assert list(rows.values_list('sales_order_id', flat=True)) == [order.pk]
    assert not omitted
    scope = DataScope.objects.get(role_id=UserRole.objects.get(user=actor).role_id)
    scope.config = {'regions': ['PH'], 'warehouse_ids': [warehouse.pk]}
    scope.save(update_fields=['config'])
    rows, omitted = _platform_sales_scope(actor, items)
    assert not rows.exists()
    assert omitted
