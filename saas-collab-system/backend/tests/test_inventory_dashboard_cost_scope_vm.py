import pytest
from apps.permissions.models import Permission, DataScope, UserRole
from apps.supply_chain.cost_ledger import entries_for
from apps.sales_management.inventory_dashboard_cost_scope import current_cost_entries
from tests.test_supply_chain_v2_foundation import world
from tests.test_supply_chain_v2_costs import pilot, calculate
from tests.test_sales_management import user_for, grant

pytestmark = pytest.mark.django_db


def test_menu_only_current_owner_rows_match_ledger_and_keep_country_sku_branches(world):
    buyer, api, shipment = pilot(world)
    calculate(api, 'shipment', shipment, key='dashboard-cost-v1')
    calculate(api, 'shipment', shipment, key='dashboard-cost-v2')
    actor = user_for(world['tenant'], 'dashboard-cost-menu')
    code = 'menu.sales_management.inventory_workbench.view'
    grant(actor, code)
    menu = Permission.objects.get(code=code)
    menu.permission_type = 'menu'
    menu.metadata = {'action_codes': ['sales_management.view'], 'status': 'active'}
    menu.save()
    rows, omitted, admitted = current_cost_entries(actor)
    expected = set(entries_for(buyer).values_list('pk', flat=True))
    assert expected
    assert set(rows.values_list('pk', flat=True)) == expected
    assert admitted and not omitted
    from apps.supply_chain import services
    from apps.supply_chain.models import CostEntry, CostVersion, domain_write
    from tests.test_supply_chain_v2_foundation import shipment_payload
    other = services.create_supplier_shipment(buyer,
        shipment_payload(world, shipment.order, 'other-owner', number='SH-OTHER-OWNER', lines=[{'sku_id': world['sku'].pk, 'quantity': 1}]),
        idempotency_key='other-owner')
    version = CostVersion.objects.filter(shipment=shipment).order_by('-sequence').first()
    with domain_write():
        mismatched = CostEntry.objects.create(tenant=actor.tenant, created_by=buyer,
            cost_version=version, shipment_line=other.lines.first(), quantity=1)
    assert mismatched.pk not in set(current_cost_entries(actor)[0].values_list('pk', flat=True))
    assert not actor.is_superuser
    from rest_framework.test import APIRequestFactory, force_authenticate
    from django.urls import resolve
    url = '/api/internal/commerce/inventory/dashboard/'
    request = APIRequestFactory().get(url, {'section': 'capital'})
    force_authenticate(request, user=actor)
    response = resolve(url).func(request)
    assert response.status_code == 200
    assert 'transit' in response.data['data']['capital_metrics']
    scope = DataScope.objects.get(role_id=UserRole.objects.get(user=actor).role_id)
    scope.config = {'regions': ['US'], 'sku_ids': [world['sku'].pk]}
    scope.scope_type = 'custom'
    scope.save(update_fields=['config', 'scope_type'])
    rows, omitted, admitted = current_cost_entries(actor)
    assert set(rows.values_list('shipment_line__sku_id', flat=True)) == {world['sku'].pk}
    assert admitted and not omitted
    scope.config = {'regions': ['CA'], 'sku_ids': [world['sku'].pk]}
    scope.save(update_fields=['config'])
    assert not current_cost_entries(actor)[0].exists()
    scope.config = {'regions': ['US'], 'warehouse_ids': [123]}
    scope.save(update_fields=['config'])
    rows, omitted, admitted = current_cost_entries(actor)
    assert not rows.exists()
    assert omitted and not admitted
