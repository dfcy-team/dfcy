from datetime import timedelta

import pytest

from apps.commerce.models import InventorySnapshot
from apps.integrations.models import WarehouseAuthorization
from apps.masterdata.models import WarehouseMaster
from apps.permissions.models import DataScope
from tests.test_sales_management import NOW, client_for, create_run, create_scope, grant, user_for


pytestmark = pytest.mark.django_db
WORKBENCH = "/api/internal/commerce/inventory/workbench/"
CATEGORY = "/api/internal/commerce/inventory/category-query/"


@pytest.fixture(autouse=True)
def complete_batch_reads_enabled(settings):
    settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED = True


def _complete_run(tenant, warehouse, actor, suffix, finished_at, *, failed_count=0, complete=True):
    run = create_run(tenant, "inventory_snapshot", suffix, platform="jifeng_wms")
    authorization = WarehouseAuthorization.objects.create(
        tenant=tenant, integration_config=run.sync_job.integration_config, warehouse=warehouse,
        provider="jifeng_wms", status="active", external_warehouse_code=suffix,
        external_warehouse_region=warehouse.country_code, created_by=actor, updated_by=actor,
    )
    run.sync_job.warehouse_authorization = authorization
    run.sync_job.save(update_fields=["warehouse_authorization"])
    run.status = "success"
    run.failed_count = failed_count
    run.finished_at = finished_at
    run.masked_log = {"decision_source": {
        "started_from_initial_cursor": complete,
        "ended_without_cursor": True,
        "all_records_valid": complete,
    }}
    run.save(update_fields=["status", "failed_count", "finished_at", "masked_log"])
    return run


def _snapshot(tenant, warehouse, run, sku, *, at=None, available=1, on_hand=None, provided=None,
              internal_sku=None):
    return InventorySnapshot.objects.create(
        tenant=tenant, warehouse=warehouse, source_run=run, site_code=warehouse.country_code,
        source_sku=sku, internal_sku=internal_sku, snapshot_at_utc=at or run.finished_at,
        on_hand_qty=available if on_hand is None else on_hand, available_qty=available,
        provided_quantity_fields=provided or ["on_hand_qty", "available_qty"],
        payload_hash="a" * 64,
    )


def test_true_path_selects_latest_eligible_complete_batch_not_partial_or_failed():
    tenant, _, _, warehouse = create_scope("cloud583-eligible-batches")
    actor = user_for(tenant, "cloud583-eligible-reader")
    grant(actor, "sales_management.view")
    good_old = _complete_run(tenant, warehouse, actor, "good-old", NOW, complete=True)
    good_latest = _complete_run(tenant, warehouse, actor, "good-latest", NOW + timedelta(minutes=1))
    failed_latest = _complete_run(tenant, warehouse, actor, "failed-latest", NOW + timedelta(minutes=2), failed_count=1)
    partial = _complete_run(tenant, warehouse, actor, "partial-latest", NOW + timedelta(minutes=3), complete=False)
    _snapshot(tenant, warehouse, good_old, "OLD", available=7)
    _snapshot(tenant, warehouse, good_latest, "CURRENT", available=5)
    _snapshot(tenant, warehouse, failed_latest, "FAILED", available=90)
    _snapshot(tenant, warehouse, partial, "PARTIAL", available=80)

    response = client_for(actor).get(WORKBENCH, {"risk": "low"})
    assert response.status_code == 200
    assert [row["source_sku"] for row in response.json()["data"]["focus"]] == ["CURRENT"]
    assert response.json()["data"]["totals"]["available"] == 5


def test_true_path_authorizes_warehouse_without_cross_tenant_leak():
    tenant, _, _, warehouse = create_scope("cloud583-auth-visible")
    hidden_warehouse = WarehouseMaster.objects.create(
        tenant=tenant, code="cloud583-hidden", name="Unauthorized warehouse",
        country_code=warehouse.country_code,
    )
    actor = user_for(tenant, "cloud583-auth-reader")
    grant(actor, "sales_management.view", scope_type=DataScope.ScopeType.CUSTOM,
          config={"warehouse_ids": [warehouse.pk]})
    run = _complete_run(tenant, warehouse, actor, "auth-visible", NOW)
    _snapshot(tenant, warehouse, run, "VISIBLE", available=0, on_hand=12)
    hidden_run = _complete_run(tenant, hidden_warehouse, actor, "auth-hidden", NOW)
    _snapshot(tenant, hidden_warehouse, hidden_run, "SAME-TENANT-HIDDEN", available=0, on_hand=12)

    other_tenant, _, _, other_warehouse = create_scope("cloud583-auth-foreign")
    other_actor = user_for(other_tenant, "cloud583-auth-foreign-reader")
    other_run = _complete_run(other_tenant, other_warehouse, other_actor, "auth-foreign", NOW)
    _snapshot(other_tenant, other_warehouse, other_run, "FOREIGN", available=0, on_hand=99)

    response = client_for(actor).get(WORKBENCH, {"risk": "out"})
    assert response.status_code == 200
    data = response.json()["data"]
    assert [row["source_sku"] for row in data["focus"]] == ["VISIBLE"]
    assert data["totals"]["sku_count"] == 1
    assert data["totals"]["on_hand"] == 12


def test_true_path_unmapped_unknown_quantities_and_category_minus_one_agree():
    from apps.masterdata.models import CountrySiteMaster
    from apps.products.models import ProductSKU, ProductSPU

    tenant, _, _, warehouse = create_scope("cloud583-unmapped")
    actor = user_for(tenant, "cloud583-unmapped-reader")
    grant(actor, "sales_management.view")
    grant(actor, "sales_management.skus.view")
    country = CountrySiteMaster.objects.create(
        tenant=tenant, code="cloud583-ph", name="Philippines", country_code="PH",
    )
    run = _complete_run(tenant, warehouse, actor, "unmapped", NOW)
    # RAW-UNKNOWN is known to have on-hand stock, but the source did not provide availability.
    row = _snapshot(tenant, warehouse, run, "RAW-UNKNOWN", available=0, on_hand=12,
                    provided=["on_hand_qty"])
    row.internal_sku = None
    row.save(update_fields=["internal_sku"])
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="C583-MAPPED")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="C583-MAPPED-SKU")
    _snapshot(tenant, warehouse, run, sku.sku_code, available=3, on_hand=4, internal_sku=sku)

    api = client_for(actor)
    params = {"country_id": country.pk, "level": "unmapped"}
    unmapped = api.get(CATEGORY, params)
    category_minus_one = api.get(CATEGORY, {"country_id": country.pk, "category_id": -1})
    assert unmapped.status_code == category_minus_one.status_code == 200
    result = unmapped.json()["data"]
    assert result["count"] == 1
    assert result["results"][0]["source_sku"] == "RAW-UNKNOWN"
    assert result["results"][0]["on_hand_qty"] == 12
    assert result["results"][0]["available_qty"] is None
    assert category_minus_one.json()["data"]["count"] == result["count"]
    assert category_minus_one.json()["data"]["results"] == result["results"]


def test_true_path_pages_complete_batch_without_overlap_and_with_bounded_queries():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from apps.products.models import ProductSKU, ProductSPU

    tenant, _, _, warehouse = create_scope("cloud583-pages")
    actor = user_for(tenant, "cloud583-pages-reader")
    grant(actor, "sales_management.view")
    run = _complete_run(tenant, warehouse, actor, "pages", NOW)
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="C583-PAGES")
    skus = [ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=f"C583-PAGE-{index:03}")
            for index in range(61)]
    InventorySnapshot.objects.bulk_create([
        InventorySnapshot(
            tenant=tenant, warehouse=warehouse, source_run=run, site_code=warehouse.country_code,
            internal_sku=sku, source_sku=sku.sku_code, snapshot_at_utc=NOW, on_hand_qty=3, available_qty=3,
            provided_quantity_fields=["on_hand_qty", "available_qty"], payload_hash="b" * 64,
        ) for index, sku in enumerate(skus)
    ])
    api = client_for(actor)
    params = {"sales_report": "true", "risk": "stock_no_sales", "warehouse_id": warehouse.pk}
    with CaptureQueriesContext(connection) as first_queries:
        first = api.get(WORKBENCH, {**params, "offset": 0})
    with CaptureQueriesContext(connection) as second_queries:
        second = api.get(WORKBENCH, {**params, "offset": 50})
    assert first.status_code == second.status_code == 200
    first_data, second_data = first.json()["data"], second.json()["data"]
    assert len(first_data["focus"]) == 50 and len(second_data["focus"]) == 11
    first_ids = {row["source_sku"] for row in first_data["focus"]}
    second_ids = {row["source_sku"] for row in second_data["focus"]}
    assert len(first_ids | second_ids) == 61 and not first_ids & second_ids
    assert first_data["focus_total"] == second_data["focus_total"] == 61
    # Keep a non-regressing, row-count-independent query budget for the API path.
    assert len(second_queries) <= len(first_queries) + 2
    with CaptureQueriesContext(connection) as one_query:
        one = api.get(WORKBENCH, {**params, "offset": 0, "limit": 1})
    with CaptureQueriesContext(connection) as many_queries:
        many = api.get(WORKBENCH, {**params, "offset": 0, "limit": 50})
    assert one.status_code == many.status_code == 200
    assert len(one.json()["data"]["focus"]) == 1
    assert len(many.json()["data"]["focus"]) == 50
    product_queries = lambda captured: sum(
        "products_productsku" in query["sql"] or "products_productspu" in query["sql"]
        for query in captured
    )
    assert product_queries(many_queries) == product_queries(one_query)
