from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.integrations.models import MarketplaceProductMapping
from apps.masterdata.models import PlatformWarehouseLocation, WarehouseMaster
from .models import PlatformRegionalStock, PlatformStockBatch

QUANTITY_FIELDS = ("on_hand_qty", "available_qty", "reserved_qty", "in_transit_qty", "defective_qty")
ROW_FIELDS = ("location_id", "source_sku", "internal_sku_id", *QUANTITY_FIELDS)


def _warehouse_context(tenant, warehouse_id, source_run, allowed_statuses):
    warehouse = WarehouseMaster.objects.select_for_update().select_related("owner_store").filter(pk=warehouse_id, tenant=tenant).first()
    if warehouse is None or warehouse.warehouse_type != "platform" or not warehouse.owner_store_id:
        raise ValidationError("A store-owned platform warehouse is required.")
    job = source_run.sync_job
    authorization = job.store_authorization
    if (source_run.tenant_id != tenant.pk or source_run.status not in allowed_statuses
            or job.tenant_id != tenant.pk or job.integration_config.tenant_id != tenant.pk
            or job.resource_type != "inventory_snapshot" or authorization is None
            or authorization.tenant_id != tenant.pk or authorization.store_id != warehouse.owner_store_id
            or authorization.status != "active" or authorization.integration_config_id != job.integration_config_id):
        raise ValidationError("The source run must be authorized for the warehouse's store.")
    return warehouse, authorization


def _mapped_skus(tenant, warehouse, authorization, rows):
    codes = {str(row.get(key) or "").strip() for row in rows for key in ("source_sku", "seller_sku", "platform_variant_id")}
    codes.discard("")
    mappings = MarketplaceProductMapping.objects.filter(
        tenant=tenant, platform=authorization.platform, store_mapping__store_id=warehouse.owner_store_id,
        store_mapping__status="active", status="mapped", sku__tenant=tenant,
    ).filter(Q(platform_sku__in=codes) | Q(platform_variant_id__in=codes))
    candidates = {"platform_variant_id": {}, "platform_sku": {}}
    for mapping in mappings:
        for field in candidates:
            code = getattr(mapping, field)
            if code in codes:
                candidates[field].setdefault(code, set()).add(mapping.sku_id)
    return candidates


def _prepare_rows(tenant, warehouse, authorization, rows):
    rows = list(rows)
    locations = {row.pk: row for row in PlatformWarehouseLocation.objects.filter(warehouse=warehouse, tenant=tenant)}
    mappings = _mapped_skus(tenant, warehouse, authorization, rows)
    prepared = []
    identities = set()
    for row in rows:
        location = locations.get(row.get("location_id"))
        source_sku = str(row.get("source_sku") or "").strip()
        identity = (row.get("location_id"), source_sku)
        if location is None or not source_sku or identity in identities:
            raise ValidationError("Regional rows require a mapped location and unique source SKU.")
        identities.add(identity)
        quantities = {}
        for field in QUANTITY_FIELDS:
            value = row.get(field)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValidationError({field: "A non-negative integer or an unknown value is required."})
            quantities[field] = value
        sku_ids = set()
        lookups = [("platform_variant_id", "platform_variant_id"), ("platform_sku", "seller_sku")]
        if not row.get("platform_variant_id") and not row.get("seller_sku"):
            lookups.append(("platform_sku", "source_sku"))
        for field, key in lookups:
            sku_ids = mappings[field].get(str(row.get(key) or "").strip(), set())
            if sku_ids:
                break
        if len(sku_ids) > 1:
            raise ValidationError("Platform SKU mapping is ambiguous within the store.")
        prepared.append(PlatformRegionalStock(
            location=location, source_sku=source_sku,
            internal_sku_id=next(iter(sku_ids)) if sku_ids else None, **quantities))
    return prepared


def _batch(tenant, warehouse, source_run, snapshot_at):
    if timezone.is_naive(snapshot_at):
        raise ValidationError("A timezone-aware snapshot timestamp is required.")
    batch, created = PlatformStockBatch.objects.get_or_create(
        tenant=tenant, warehouse=warehouse, source_run=source_run, defaults={"snapshot_at_utc": snapshot_at})
    if not created and batch.snapshot_at_utc != snapshot_at:
        raise ValidationError("Retries must retain the original snapshot timestamp.")
    return batch


def _row_values(row):
    return tuple(getattr(row, field) for field in ROW_FIELDS)


@transaction.atomic
def stage_platform_stock_page(*, tenant, warehouse_id, source_run, snapshot_at, rows):
    """Persist a retry-safe page without exposing an incomplete warehouse snapshot."""
    warehouse, authorization = _warehouse_context(tenant, warehouse_id, source_run, {"running"})
    prepared = _prepare_rows(tenant, warehouse, authorization, rows)
    batch = _batch(tenant, warehouse, source_run, snapshot_at)
    if batch.is_published:
        raise ValidationError("A published snapshot cannot accept additional pages.")
    existing = {(row.location_id, row.source_sku): row for row in batch.rows.all()}
    additions = []
    results = []
    for row in prepared:
        identity = (row.location_id, row.source_sku)
        previous = existing.get(identity)
        if previous is not None and _row_values(previous) != _row_values(row):
            raise ValidationError("A repeated page conflicts with staged regional stock.")
        if previous is None:
            row.batch = batch
            additions.append(row)
        results.append({"action": "skipped" if previous else "created"})
    PlatformRegionalStock.objects.bulk_create(additions)
    return results


@transaction.atomic
def seal_platform_stock(*, tenant, warehouse_id, source_run):
    """Called inside sync success finalization so checkpoint and publication commit together."""
    warehouse, _authorization = _warehouse_context(tenant, warehouse_id, source_run, {"success"})
    batch = PlatformStockBatch.objects.filter(tenant=tenant, warehouse=warehouse, source_run=source_run).first()
    if batch is None:
        raise ValidationError("The sync run has no complete staged stock batch.")
    if not batch.is_published:
        batch.is_published = True
        batch.save(update_fields=["is_published"])
    return batch


@transaction.atomic
def publish_platform_stock(*, tenant, warehouse_id, source_run, snapshot_at, rows, complete=False):
    """Publish a fully collected snapshot; published batches are immutable."""
    if complete is not True:
        raise ValidationError("Only a complete regional snapshot can be published.")
    warehouse, authorization = _warehouse_context(tenant, warehouse_id, source_run, {"success"})
    prepared = _prepare_rows(tenant, warehouse, authorization, rows)
    batch = _batch(tenant, warehouse, source_run, snapshot_at)
    if batch.is_published:
        incoming = sorted(_row_values(row) for row in prepared)
        existing = sorted(batch.rows.values_list(*ROW_FIELDS))
        if existing != incoming:
            raise ValidationError("A published snapshot is immutable; use a new snapshot run.")
        return batch
    if batch.rows.exists():
        raise ValidationError("Staged snapshots must be sealed through sync finalization.")
    for row in prepared:
        row.batch = batch
    PlatformRegionalStock.objects.bulk_create(prepared)
    batch.is_published = True
    batch.save(update_fields=["is_published"])
    return batch
