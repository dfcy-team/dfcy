from unittest.mock import Mock
import pytest
from django.utils import timezone
from apps.masterdata.models import WarehouseMaster, PlatformWarehouseLocation
from apps.commerce.models import PlatformStockBatch
from apps.integrations.platform_stock_adapter import MarketplaceStockAdapter
from tests.test_shopee_tiktok_finance_ingestion import _finance_scope

pytestmark = pytest.mark.django_db


def test_stock_adapter_stages_then_seals_complete_store_owned_batch_without_network():
    tenant, store, config, authorization, job, run = _finance_scope("wildberries")
    warehouse = WarehouseMaster.objects.create(tenant=tenant, code="WB-owned", name="WB", country_code=store.country_code, warehouse_type="platform", owner_store=store)
    job.resource_type = "inventory_snapshot"
    job.sync_scope = {"warehouse_id": warehouse.pk, "wb_token_profile": "personal"}
    job.save(update_fields=["resource_type", "sync_scope"])
    run.status = "running"
    run.started_at = timezone.now()
    run.save(update_fields=["status", "started_at"])
    client = Mock()
    adapter = MarketplaceStockAdapter(config, client=client)
    adapter.bind_run(run)
    adapter.validate_configuration(job)
    client.preflight.assert_called_once()
    record = adapter.normalize_record({"source_sku": "WB-SKU", "warehouse_name": "Node", "external_warehouse_code": "Node", "on_hand_qty": 8})
    assert adapter.persist_records(job, [record]) == [{"action": "created"}]
    batch = PlatformStockBatch.objects.get(source_run=run)
    assert not batch.is_published
    assert batch.rows.get().on_hand_qty == 8
    assert batch.rows.get().available_qty is None
    assert PlatformWarehouseLocation.objects.get(pk=record["location_id"]).warehouse_id == warehouse.pk
    run.status = "success"
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at"])
    adapter.after_run_success(job)
    batch.refresh_from_db()
    assert batch.is_published
    client.fetch_inventory.assert_not_called()
