"""Atomic, read-only storage for provider warehouse document observations."""
import hashlib
import json
from datetime import UTC, datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.commerce.inventory_sku_mapping import resolve_inventory_skus
from apps.commerce.warehouse_document_models import WarehouseDocument, WarehouseDocumentLine
from apps.integrations.models import PlatformIntegrationConfig, SyncJob, SyncRun, WarehouseAuthorization
from apps.masterdata.models import WarehouseMaster


_HEADER_STRING_FIELDS = (
    "reference_no", "warehouse_code", "status_code", "status_name", "transfer_warehouse_code",
    "transfer_shipway_code", "fba_warehouse_code", "created_time_raw", "updated_time_raw",
    "shipway_code", "tracking_reference_masked", "finished_time_raw", "query_reference_no",
)
_LINE_STRING_FIELDS = ("source_sku", "wms_sku", "customer_sku", "box_no", "customer_box_no")
_RESOURCE_BY_KIND = {
    WarehouseDocument.Kind.INBOUND: "warehouse_inbound_documents",
    WarehouseDocument.Kind.PLATFORM_SHIPMENT: "warehouse_platform_shipments",
}


def _required_string(mapping, key, *, max_length, allow_empty=False):
    value = mapping.get(key)
    if not isinstance(value, str) or (not allow_empty and not value) or len(value) > max_length:
        raise ValidationError({key: "Expected a valid string."})
    return value


def _optional_string(mapping, key, *, max_length):
    value = mapping.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise ValidationError({key: "Expected a string or null."})
    return value


def _quantity(mapping, key):
    value = mapping.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError({key: "Expected a non-negative integer or null."})
    return value


def _observed_at(value):
    if not isinstance(value, str):
        raise ValidationError({"observed_at": "Expected an aware UTC ISO timestamp."})
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError({"observed_at": "Expected an aware UTC ISO timestamp."}) from None
    if result.utcoffset() is None or result.utcoffset().total_seconds() != 0:
        raise ValidationError({"observed_at": "Expected an aware UTC ISO timestamp."})
    return result.astimezone(UTC)


def _inbound_type(value):
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValidationError({"inbound_type": "Expected 1, 2, or empty."})
    if value in (1, "1"):
        return 1
    if value in (2, "2"):
        return 2
    raise ValidationError({"inbound_type": "Expected 1, 2, or empty."})


def _normalize_document(document):
    if not isinstance(document, dict):
        raise ValidationError("Document must be an object.")
    provider = _required_string(document, "provider", max_length=32)
    partner_code = _required_string(document, "partner_code", max_length=64)
    kind = _required_string(document, "kind", max_length=24)
    if kind not in _RESOURCE_BY_KIND:
        raise ValidationError({"kind": "Unsupported document kind."})
    external_id = _required_string(document, "external_id", max_length=160)
    warehouse_code = _required_string(document, "warehouse_code", max_length=160)
    inbound_type = _inbound_type(document.get("inbound_type"))
    shipped = document.get("shipped")
    if shipped is not None and not isinstance(shipped, bool):
        raise ValidationError({"shipped": "Expected a boolean or null."})
    coverage = _required_string(document, "coverage", max_length=32)
    if coverage not in WarehouseDocument.Coverage.values:
        raise ValidationError({"coverage": "Unsupported coverage value."})
    if kind == WarehouseDocument.Kind.PLATFORM_SHIPMENT and inbound_type is not None:
        raise ValidationError({"inbound_type": "Platform shipments do not have an inbound type."})
    query_reference_no = _optional_string(document, "query_reference_no", max_length=160)
    if kind == WarehouseDocument.Kind.PLATFORM_SHIPMENT and not query_reference_no:
        raise ValidationError({"query_reference_no": "Platform shipment storage requires a provided lookup reference."})
    if coverage == WarehouseDocument.Coverage.TRANSFER_INBOUND_ONLY and not (
        kind == WarehouseDocument.Kind.INBOUND and inbound_type == 2
    ):
        raise ValidationError({"coverage": "Transfer-inbound coverage requires inbound type 2."})
    if kind == WarehouseDocument.Kind.INBOUND and inbound_type == 2 and coverage != WarehouseDocument.Coverage.TRANSFER_INBOUND_ONLY:
        raise ValidationError({"coverage": "Inbound type 2 must be labeled transfer-inbound-only."})
    lines = document.get("lines")
    if not isinstance(lines, list):
        raise ValidationError({"lines": "Expected a list."})
    normalized_lines = []
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            raise ValidationError({"lines": f"Line {index} must be an object."})
        normalized = {key: _required_string(line, key, max_length=160) if key == "source_sku"
                      else _optional_string(line, key, max_length=160) for key in _LINE_STRING_FIELDS}
        normalized["quantity"] = _quantity(line, "quantity")
        normalized["received_quantity"] = _quantity(line, "received_quantity")
        normalized_lines.append(normalized)
    # The source provides no stable line IDs. A canonical snapshot ordering
    # makes payload hashes order independent while retaining duplicate lines.
    normalized_lines.sort(key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
    header = {
        "provider": provider,
        "partner_code": partner_code,
        "kind": kind,
        "external_id": external_id,
        "inbound_type": inbound_type,
        "shipped": shipped,
        "coverage": coverage,
        "observed_at": _observed_at(document.get("observed_at")),
    }
    for field in _HEADER_STRING_FIELDS:
        if field == "warehouse_code":
            header[field] = _required_string(document, field, max_length=160)
        else:
            max_length = 80 if field in {"status_code", "shipway_code"} else 120 if field == "tracking_reference_masked" else 160
            header[field] = _optional_string(document, field, max_length=max_length)
    payload = {**{key: value for key, value in header.items() if key != "observed_at"}, "lines": normalized_lines}
    payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return header, normalized_lines, payload_hash


def _validate_scope(*, sync_job, source_run, document, header):
    if not isinstance(sync_job, SyncJob) or not isinstance(source_run, SyncRun):
        raise ValidationError("A sync job and source run are required.")
    auth = sync_job.warehouse_authorization
    if (sync_job.tenant_id != source_run.tenant_id or source_run.sync_job_id != sync_job.pk
            or sync_job.tenant_id != sync_job.integration_config.tenant_id
            or sync_job.resource_type != _RESOURCE_BY_KIND[header["kind"]]
            or auth is None or auth.tenant_id != sync_job.tenant_id
            or auth.integration_config_id != sync_job.integration_config_id
            or auth.warehouse.tenant_id != sync_job.tenant_id
            or auth.status != WarehouseAuthorization.Status.ACTIVE
            or auth.warehouse.status != "active"
            or auth.provider != "hualei_wms"
            or sync_job.integration_config.platform != "hualei_wms"
            or header["provider"] != auth.provider
            or header["partner_code"] != (sync_job.integration_config.platform_config or {}).get("partner_code")
            or (auth.external_warehouse_code and header["warehouse_code"] != auth.external_warehouse_code)):
        raise ValidationError("Warehouse document, job, account, run, or warehouse scope does not match.")
    if source_run.tenant_id != sync_job.tenant_id:
        raise ValidationError("Source run must belong to the sync job tenant.")
    return auth


def upsert_warehouse_document(*, sync_job, source_run, document):
    """Store one complete upstream document snapshot without business effects."""
    header, lines, payload_hash = _normalize_document(document)
    auth = _validate_scope(sync_job=sync_job, source_run=source_run, document=document, header=header)
    tenant_id = sync_job.tenant_id
    warehouse_id = auth.warehouse_id
    idempotency_key = hashlib.sha256(
        "|".join(map(str, (tenant_id, warehouse_id, header["provider"], header["partner_code"],
                            header["kind"], header["external_id"]))).encode("utf-8")
    ).hexdigest()
    try:
        with transaction.atomic():
            # Lock account then warehouse so same-account first sightings and
            # same-warehouse writes serialize before the header exists.
            PlatformIntegrationConfig.objects.select_for_update().get(
                pk=sync_job.integration_config_id, tenant_id=tenant_id,
            )
            warehouse = WarehouseMaster.objects.select_for_update().get(pk=warehouse_id, tenant_id=tenant_id)
            del warehouse
            account_identity = dict(
                tenant_id=tenant_id, provider=header["provider"], partner_code=header["partner_code"],
                kind=header["kind"], external_id=header["external_id"],
            )
            owner = WarehouseDocument.objects.select_for_update().filter(**account_identity).first()
            if owner and (owner.warehouse_id != warehouse_id or owner.integration_config_id != sync_job.integration_config_id):
                raise ValidationError("Document account and warehouse ownership cannot be changed.")
            identity = dict(
                tenant_id=tenant_id, warehouse_id=warehouse_id, provider=header["provider"],
                partner_code=header["partner_code"], kind=header["kind"], external_id=header["external_id"],
            )
            existing = WarehouseDocument.objects.select_for_update().filter(**identity).first()
            if existing:
                if existing.integration_config_id != sync_job.integration_config_id:
                    raise ValidationError("Document account ownership cannot be changed.")
                if header["observed_at"] < existing.observed_at:
                    raise ValidationError({"observed_at": "Stale document snapshots cannot overwrite newer observations."})
                if existing.payload_hash == payload_hash:
                    existing.source_run = source_run
                    existing.observed_at = header["observed_at"]
                    existing.query_reference_no = header["query_reference_no"]
                    existing.save(update_fields=("source_run", "observed_at", "query_reference_no", "updated_at"))
                    return {"action": "skipped", "idempotency_key": idempotency_key, "id": existing.pk}
                for key, value in header.items():
                    setattr(existing, key, value)
                existing.source_run = source_run
                existing.payload_hash = payload_hash
                existing.save()
                existing.lines.all().delete()
                action = "updated"
                document_row = existing
            else:
                document_row = WarehouseDocument.objects.create(
                    tenant_id=tenant_id, integration_config=sync_job.integration_config,
                    warehouse_id=warehouse_id, source_run=source_run,
                    **header, payload_hash=payload_hash,
                )
                action = "created"

            pairs = [(line["source_sku"], "", header["observed_at"]) for line in lines]
            resolved = resolve_inventory_skus(tenant=sync_job.tenant, warehouse=auth.warehouse,
                                              sku_pairs=pairs, snapshot_times={}) if pairs else {}
            rows = []
            for position, line in enumerate(lines):
                sku_id, mapping_rule = resolved.get((line["source_sku"], "", header["observed_at"]), (None, "unmatched"))
                rows.append(WarehouseDocumentLine(
                    document=document_row, position=position, **line,
                    internal_sku_id=sku_id, mapping_rule=mapping_rule,
                ))
            WarehouseDocumentLine.objects.bulk_create(rows)
            return {"action": action, "idempotency_key": idempotency_key, "id": document_row.pk}
    except IntegrityError as exc:
        # The warehouse row lock serializes normal production writers. This is
        # a defensive conflict path for databases without row-level locking.
        raise ValidationError("Concurrent warehouse document write conflicted; retry the read-only sync.") from exc
