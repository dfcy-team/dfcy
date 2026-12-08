import pytest
from django.core.cache.backends.locmem import LocMemCache
from django.utils import timezone
from apps.permissions.models import Permission, Role, UserRole, DataScope
from apps.commerce.inventory_batch_reading import publish_complete_run
from apps.sales_management.inventory_dashboard_access import resolve_inventory_access, MENU
from apps.sales_management.inventory_dashboard_precompute import build_core, read_core
from tests.test_inventory_workbench import _snapshot
from tests.test_sales_management import create_scope, create_run, user_for

pytestmark = pytest.mark.django_db


def test_real_published_batch_build_and_actor_bound_cache_read():
    tenant, _, _, warehouse = create_scope("dashboard-core-build")
    actor = user_for(tenant, "dashboard-core-build-viewer")
    menu, _ = Permission.objects.get_or_create(code=MENU, defaults={"name": MENU, "module": "sales_management", "action": "inventory_workbench.view", "permission_type": "menu"})
    menu.permission_type = "menu"
    menu.metadata = {"action_codes": ["sales_management.view"], "status": "active"}
    menu.save()
    role = Role.objects.create(tenant=tenant, code="dashboard-core-viewer", name="viewer")
    role.permissions.add(menu)
    UserRole.objects.create(tenant=tenant, user=actor, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type="all", config={})
    run = create_run(tenant, "inventory_snapshot", "core-build", platform="jifeng_wms")
    snapshot = _snapshot(tenant, warehouse, run, "CORE-SKU", timezone.now(), 7, on_hand=9)
    snapshot.provided_quantity_fields = ["on_hand_qty", "available_qty", "reserved_qty"]
    snapshot.save(update_fields=["provided_quantity_fields"])
    run.status = "success"
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at"])
    batch = publish_complete_run(tenant_id=tenant.pk, warehouse_id=warehouse.pk, run_id=run.pk, expected_count=1)
    # Actor can see a second warehouse, but the explicitly requested first
    # warehouse must exclusively determine both selection and result facts.
    from apps.masterdata.models import WarehouseMaster
    second = WarehouseMaster.objects.create(tenant=tenant, code="core-second", name="Second", country_code="PH", warehouse_type="third_party")
    second_run = create_run(tenant, "inventory_snapshot", "core-second", platform="jifeng_wms")
    _snapshot(tenant, second, second_run, "SECOND", timezone.now(), 99, on_hand=99)
    second_run.status="success"; second_run.finished_at=timezone.now(); second_run.save(update_fields=["status","finished_at"])
    publish_complete_run(tenant_id=tenant.pk, warehouse_id=second.pk, run_id=second_run.pk, expected_count=1)
    current, fingerprint = resolve_inventory_access(actor)
    cache = LocMemCache("dashboard-core-test", {})
    spec = dict(cache=cache, tenant_id=tenant.pk, actor_id=current.pk, scope_fingerprint=fingerprint,
                platform="warehouse_sources_v1", warehouse_ids=[warehouse.pk])
    result = build_core(**spec)
    assert result["status"] == "ready"
    data = read_core(**spec, result_id=result["result_key"])
    assert data["totals"]["on_hand"] == "9"
    assert data["totals"]["available"] == "7"
    assert data["selected_batch_ids"] == [batch.pk]
    assert data["precompute"]["result_id"] == result["result_key"]
    assert second.pk not in [row["warehouse_id"] for row in data["warehouses"]]
    # A completed, explicitly published empty batch is valid evidence rather
    # than an absent warehouse, including when the actor has ALL scope.
    empty_run = create_run(tenant, "inventory_snapshot", "core-empty", platform="jifeng_wms")
    empty_run.masked_log={"inventory_warehouse_scope":{"version":"internal-warehouse-master-v1","warehouse_ids":[second.pk]}}; empty_run.save(update_fields=["masked_log"])
    empty_run.status="success"; empty_run.finished_at=timezone.now(); empty_run.save(update_fields=["status","finished_at"])
    empty_batch = publish_complete_run(tenant_id=tenant.pk, warehouse_id=second.pk, run_id=empty_run.pk, expected_count=0)
    empty_spec={**spec,"cache":LocMemCache("core-empty-result",{}),"warehouse_ids":[second.pk]}
    empty_result=build_core(**empty_spec)
    assert empty_result["status"] == "ready"
    empty_data=read_core(**empty_spec,result_id=empty_result["result_key"])
    assert second.pk not in empty_data["snapshot"]["missing_warehouse_ids"]
    # A warehouse is not a substitute for the fact's country. Bind the exact
    # country into both the cache namespace and the frozen row predicate.
    scoped_spec = {**spec, "site_code": "TH"}
    from unittest.mock import patch
    with patch('apps.sales_management.inventory_dashboard_precompute_enrichment._movements',
            side_effect=lambda request: {'status': 'empty', 'tested_site': request.query_params.get('site_code')}):
        scoped_result = build_core(**scoped_spec)
    scoped = read_core(**scoped_spec, result_id=scoped_result["result_key"])
    assert scoped["totals"]["on_hand"] is None
    assert scoped["selected_batch_ids"] == []
    assert scoped["quality"]["warehouse_states"] == {warehouse.pk: "published"}
    assert scoped["trend"] == []
    assert scoped["options"]["warehouses"] == []
    assert scoped["alerts"]["items"] == []
    assert scoped['movement_trend']['tested_site'] == 'TH'
    assert scoped_result["result_key"] != result["result_key"]
