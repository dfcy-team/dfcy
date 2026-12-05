import hashlib
from rest_framework.exceptions import ValidationError

from apps.commerce.platform_stock import stage_platform_stock_page, seal_platform_stock
from apps.masterdata.models import PlatformWarehouseLocation, WarehouseMaster
from .adapters import PlatformAdapter
from .readonly_clients import ReadonlyConfigurationError
from .wildberries_stock import WildberriesStockClient
from .ozon_stock import OzonStockClient


class MarketplaceStockAdapter(PlatformAdapter):
    adapter_name = "marketplace_regional_inventory"
    execution_mode = "live_readonly"
    per_run_cursor = True

    def __init__(self, config, client=None):
        self.config = config
        self.client = client
        self.source_run = None
        self.scope = {}
        self.authorization = None
        self.warehouse = None

    def validate_configuration(self, sync_job):
        if sync_job.tenant_id != self.config.tenant_id or sync_job.integration_config_id != self.config.pk:
            raise ReadonlyConfigurationError("Sync job and platform configuration scope differ.")
        authorization = sync_job.store_authorization
        if (authorization is None or authorization.status != "active"
                or authorization.tenant_id != sync_job.tenant_id
                or authorization.integration_config_id != self.config.pk
                or authorization.platform != self.config.platform):
            raise ReadonlyConfigurationError("A matching active store authorization is required.")
        frozen = getattr(sync_job, "_frozen_sync_scope", None)
        self.scope = dict(sync_job.sync_scope or {}) if frozen is None else dict(frozen)
        self.scope.setdefault("wb_token_profile", "personal")
        warehouse_id = self.scope.get("warehouse_id")
        if type(warehouse_id) is not int:
            raise ReadonlyConfigurationError("Select a store-owned platform warehouse for this sync job.")
        self.warehouse = WarehouseMaster.objects.filter(
            pk=warehouse_id, tenant_id=sync_job.tenant_id, owner_store_id=authorization.store_id,
            warehouse_type="platform", status="active").first()
        if self.warehouse is None:
            raise ReadonlyConfigurationError("The selected warehouse does not belong to this store.")
        self.authorization = authorization
        modes = authorization.store.fulfillment_modes or []
        if modes and not (set(modes) & {"platform_fulfillment", "hybrid"}):
            raise ReadonlyConfigurationError("Store inventory is fulfilled from a shared seller warehouse, not an FBO/FBW warehouse.")
        if self.client is None:
            client_type = {"wildberries": WildberriesStockClient, "ozon": OzonStockClient}.get(self.config.platform)
            if client_type is None:
                raise ReadonlyConfigurationError("Unsupported regional inventory provider.")
            self.client = client_type(self.config, authorization=authorization)
        self.client.resource_type = "inventory_snapshot"
        self.client.preflight()

    def fetch_page(self, sync_job, cursor_value=None):
        return self.client.fetch_inventory(cursor_value, self.scope)

    def normalize_record(self, record):
        if not isinstance(record, dict) or not record.get("source_sku"):
            raise ValidationError("The platform stock row has no SKU identity.")
        name = str(record.get("warehouse_name") or "").strip()
        external_code = str(record.get("external_warehouse_code") or "").strip()
        external_id = str(record.get("external_warehouse_id") or "").strip()
        if not name or not (external_code or external_id):
            raise ValidationError("The platform stock row has no regional warehouse identity.")
        lookup = {"warehouse": self.warehouse}
        lookup["external_warehouse_id" if external_id else "external_warehouse_code"] = external_id or external_code
        digest = hashlib.sha256((external_id or external_code).encode()).hexdigest()[:24]
        location, _ = PlatformWarehouseLocation.objects.get_or_create(**lookup, defaults={
            "tenant_id": self.warehouse.tenant_id, "code": "region-" + digest, "name": name,
            "country_code": self.warehouse.country_code,
            "external_warehouse_id": external_id or None, "external_warehouse_code": external_code or None,
            "provider_location_type": record.get("provider_location_type") or "",
        })
        return {**record, "location_id": location.pk}

    def validate_record(self, record):
        return True

    def persist_records(self, sync_job, records):
        if self.source_run is None or self.source_run.started_at is None:
            raise ValidationError("A bound running synchronization run is required.")
        return stage_platform_stock_page(
            tenant=sync_job.tenant, warehouse_id=self.warehouse.pk, source_run=self.source_run,
            snapshot_at=self.source_run.started_at, rows=records)

    def get_next_cursor(self, page):
        return page.get("next_cursor") or ""

    def after_page_persist(self, sync_job, page, results):
        if self.config.platform != "ozon" or "catalog_products" not in page:
            return
        from apps.commerce.models import PlatformStockBatch, PlatformStockCatalogItem
        from django.db.models import Q
        batch = PlatformStockBatch.objects.get(tenant_id=sync_job.tenant_id,
            warehouse=self.warehouse, source_run=self.source_run)
        catalog = page["catalog_products"]
        page_key = page.get("catalog_page_key")
        if not isinstance(catalog, list) or not isinstance(page_key, str) or len(page_key) != 64:
            raise ValidationError("Ozon catalog coverage metadata is invalid.")
        # Runs/pages commit in the same transaction as their stock and cursor.
        # Repeated identities from another page invalidate the entire snapshot.
        matching = batch.catalog_items.filter(
            Q(source_product_id__in=[item["source_product_id"] for item in catalog])
            | Q(source_sku__in=[item["source_sku"] for item in catalog]))
        existing = {row.source_product_id: row for row in matching}
        by_sku = {row.source_sku: row for row in existing.values()}
        additions = []
        for item in catalog:
            product_id, sku = item["source_product_id"], item["source_sku"]
            previous = existing.get(product_id) or by_sku.get(sku)
            if previous is not None:
                if (previous.page_key, previous.source_product_id, previous.source_sku) != (page_key, product_id, sku):
                    raise ValidationError("Ozon repeats a catalog identity across pages; restart the snapshot.")
                continue
            row = PlatformStockCatalogItem(batch=batch, source_product_id=product_id, source_sku=sku, page_key=page_key)
            additions.append(row)
            existing[product_id] = row
            by_sku[sku] = row
        PlatformStockCatalogItem.objects.bulk_create(additions)
        actual = batch.catalog_items.count()
        if type(page.get("catalog_seen")) is not int or actual != page["catalog_seen"]:
            raise ValidationError("Ozon distinct catalog coverage is incomplete.")
        if not page.get("next_cursor") and page.get("catalog_total") is not None and actual != page["catalog_total"]:
            raise ValidationError("Ozon catalog does not cover the reported total_items.")

    def should_continue(self, page, previous_cursor):
        return bool(page.get("next_cursor"))

    def defer_seconds(self, page):
        return page.get("defer_seconds", 0)

    def after_run_success(self, sync_job):
        if self.source_run.failed_count:
            raise ValidationError("An incomplete regional stock run cannot publish a snapshot.")
        seal_platform_stock(tenant=sync_job.tenant, warehouse_id=self.warehouse.pk, source_run=self.source_run)
