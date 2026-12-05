import pytest
from django.utils import timezone
from apps.commerce.published_inventory_models import InventoryPublishedBatch, InventoryPublishedRow
from apps.masterdata.models import WarehouseMaster
from apps.permissions.models import Permission, Role, UserRole, DataScope
from apps.sales_management.inventory_dashboard_access import resolve_inventory_access, visible_published_rows, MENU
from tests.test_inventory_workbench import _snapshot
from tests.test_sales_management import create_scope, create_run, user_for

pytestmark = pytest.mark.django_db


def test_menu_only_native_grant_branches_filter_actual_published_rows_and_revoke():
    tenant, _, _, first = create_scope("dashboard-scope")
    second = WarehouseMaster.objects.create(tenant=tenant, code="dashboard-th", name="TH", country_code="TH", warehouse_type="third_party")
    actor = user_for(tenant, "dashboard-menu-only")
    menu, _ = Permission.objects.get_or_create(code=MENU, defaults={"name": MENU, "module": "sales_management", "action": "inventory_workbench.view", "permission_type": "menu"})
    menu.permission_type = "menu"
    menu.metadata = {"action_codes": ["sales_management.view"], "status": "active"}
    menu.save()
    scopes = []
    for index, (warehouse, country, provider) in enumerate([(first, "PH", "jifeng_wms"), (second, "TH", "best_ecapi")]):
        role = Role.objects.create(tenant=tenant, code=f"dashboard-reader-{index}", name="reader")
        role.permissions.add(menu)  # Deliberately no separate action permission.
        UserRole.objects.create(tenant=tenant, user=actor, role=role)
        scopes.append(DataScope.objects.create(tenant=tenant, role=role, scope_type="custom", config={"warehouse_ids": [warehouse.pk], "regions": [country], "platforms": [provider]}))
    expected = []
    now = timezone.now()
    for index, (warehouse, country, provider) in enumerate([(first, "PH", "jifeng_wms"), (first, "PH", "best_ecapi"), (second, "TH", "jifeng_wms"), (second, "TH", "best_ecapi")]):
        run = create_run(tenant, "inventory_snapshot", f"scope-{index}", platform=provider)
        snapshot = _snapshot(tenant, warehouse, run, f"SKU-{index}", now, 1)
        batch = InventoryPublishedBatch.objects.create(tenant_id=tenant.pk, warehouse_id=warehouse.pk, source_run=run, platform=provider, published=True, completed_at=now, evidence_reference="fixture", row_count=1, content_hash="a"*64)
        row = InventoryPublishedRow.objects.create(batch=batch, source_sku=f"SKU-{index}", payload={"source_snapshot_id": snapshot.pk})
        if index in (0, 3): expected.append(row.pk)
    current, before = resolve_inventory_access(actor)
    assert set(visible_published_rows(current, InventoryPublishedRow.objects.all()).values_list("pk", flat=True)) == set(expected)
    from apps.sales_management.inventory_followup_models import InventoryFollowup
    from apps.sales_management.inventory_dashboard_access import visible_followups
    notes = []
    for warehouse, country in [(first, "PH"), (second, "TH")]:
        notes.append(InventoryFollowup.objects.create(tenant=tenant, title="Scoped", site_code=country,
            warehouse_id=warehouse.pk, assignee=actor, created_by=actor))
    broad = InventoryFollowup.objects.create(tenant=tenant, title="Country-wide", site_code="PH",
        assignee=actor, created_by=actor)
    assert set(visible_followups(current, InventoryFollowup.objects.all()).values_list("pk", flat=True)) == {note.pk for note in notes}
    from django.urls import resolve
    from rest_framework.test import APIRequestFactory, force_authenticate
    factory = APIRequestFactory()
    endpoint = "/api/internal/commerce/inventory/followups/"
    get_request = factory.get(endpoint)
    force_authenticate(get_request, user=actor)
    response = resolve(endpoint).func(get_request)
    assert response.status_code == 200
    assert {item["id"] for item in response.data["data"]["results"]} == {note.pk for note in notes}
    post_request = factory.post(endpoint, {"title": "Denied", "site_code": "PH", "warehouse_id": first.pk}, format="json")
    force_authenticate(post_request, user=actor)
    assert resolve(endpoint).func(post_request).status_code == 403
    from django.test import override_settings
    from unittest.mock import patch, MagicMock
    dashboard_url = "/api/internal/commerce/inventory/dashboard/"
    dashboard_request = factory.get(dashboard_url, {"section": "core"})
    force_authenticate(dashboard_request, user=actor)
    with override_settings(INVENTORY_DASHBOARD_PRECOMPUTE_ENABLED=False), patch("apps.sales_management.inventory_dashboard._dashboard_cache", return_value=MagicMock()):
        dashboard_response = resolve(dashboard_url).func(dashboard_request)
    assert dashboard_response.status_code == 200
    assert dashboard_response.data["data"]["precompute"]["status"] == "not_configured"
    scopes[0].config = {"warehouse_ids": [second.pk], "regions": ["TH"], "platforms": ["best_ecapi"]}
    scopes[0].save(update_fields=["config"])
    current, after = resolve_inventory_access(actor)
    assert before != after
    assert list(visible_published_rows(current, InventoryPublishedRow.objects.all()).values_list("pk", flat=True)) == [expected[-1]]
    assert list(visible_followups(current, InventoryFollowup.objects.all()).values_list("pk", flat=True)) == [notes[-1].pk]
    # After revocation a known hidden warehouse has the same public error as an
    # unknown identity; dimension validation must not become a tenant oracle.
    from apps.sales_management.inventory_dashboard import _validate_dimensions
    from rest_framework.exceptions import ValidationError
    errors = []
    for warehouse_id in (first.pk, 999999999):
        with pytest.raises(ValidationError) as denied:
            _validate_dimensions(current, {"warehouse_id": str(warehouse_id)})
        errors.append(denied.value.detail)
    assert errors[0] == errors[1]
    _validate_dimensions(current, {"warehouse_id": str(second.pk), "country": "TH"})
    # Source-card grants are independent of inventory admission and must also
    # invalidate previously cached generations when revoked.
    alert_permission, _ = Permission.objects.get_or_create(code="alerts.view",
        defaults={"name": "Alerts", "module": "alerts", "action": "view", "permission_type": "action"})
    alert_role = Role.objects.create(tenant=tenant, code="dashboard-alerts", name="Alerts")
    alert_role.permissions.add(alert_permission)
    UserRole.objects.create(tenant=tenant, user=actor, role=alert_role)
    DataScope.objects.create(tenant=tenant, role=alert_role, scope_type="all", config={})
    _, with_alerts = resolve_inventory_access(actor)
    alert_role.permissions.remove(alert_permission)
    _, without_alerts = resolve_inventory_access(actor)
    assert with_alerts != without_alerts
    malformed = Role.objects.create(tenant=tenant, code='dashboard-old-invalid-site', name='Legacy invalid site')
    malformed.permissions.add(menu)
    UserRole.objects.create(tenant=tenant, user=actor, role=malformed)
    DataScope.objects.create(tenant=tenant, role=malformed, scope_type='custom', config={'site_ids': ['bad']})
    current, _ = resolve_inventory_access(actor)
    assert list(visible_published_rows(current, InventoryPublishedRow.objects.all()).values_list('pk', flat=True)) == [expected[-1]]
