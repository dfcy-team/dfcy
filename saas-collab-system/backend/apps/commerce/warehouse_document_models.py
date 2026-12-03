from django.core.exceptions import ValidationError
from django.db import models

from apps.common.validated_models import ValidatedWriteModel
from apps.tenants.models import Tenant


class WarehouseDocument(ValidatedWriteModel):
    """Read-only observation of an upstream warehouse document snapshot."""

    class Kind(models.TextChoices):
        INBOUND = "inbound", "Inbound"
        PLATFORM_SHIPMENT = "platform_shipment", "Platform shipment"

    class Coverage(models.TextChoices):
        PROVIDER_DOCUMENT = "provider_document", "Provider document"
        TRANSFER_INBOUND_ONLY = "transfer_inbound_only", "Transfer inbound only"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="warehouse_documents")
    integration_config = models.ForeignKey(
        "integrations.PlatformIntegrationConfig", on_delete=models.PROTECT, related_name="warehouse_documents",
    )
    warehouse = models.ForeignKey(
        "masterdata.WarehouseMaster", on_delete=models.PROTECT, related_name="observed_documents",
    )
    source_run = models.ForeignKey(
        "integrations.SyncRun", on_delete=models.PROTECT, related_name="warehouse_documents",
    )
    provider = models.CharField(max_length=32)
    partner_code = models.CharField(max_length=64)
    kind = models.CharField(max_length=24, choices=Kind.choices)
    external_id = models.CharField(max_length=160)
    reference_no = models.CharField(max_length=160, blank=True, default="")
    warehouse_code = models.CharField(max_length=160)
    status_code = models.CharField(max_length=80, blank=True, default="")
    status_name = models.CharField(max_length=160, blank=True, default="")
    inbound_type = models.PositiveSmallIntegerField(null=True, blank=True)
    transfer_warehouse_code = models.CharField(max_length=160, blank=True, default="")
    transfer_shipway_code = models.CharField(max_length=160, blank=True, default="")
    fba_warehouse_code = models.CharField(max_length=160, blank=True, default="")
    shipway_code = models.CharField(max_length=80, blank=True, default="")
    tracking_reference_masked = models.CharField(max_length=120, blank=True, default="")
    shipped = models.BooleanField(null=True, blank=True)
    created_time_raw = models.CharField(max_length=80, blank=True, default="")
    updated_time_raw = models.CharField(max_length=80, blank=True, default="")
    finished_time_raw = models.CharField(max_length=80, blank=True, default="")
    query_reference_no = models.CharField(max_length=160, blank=True, default="")
    observed_at = models.DateTimeField()
    coverage = models.CharField(max_length=32, choices=Coverage.choices)
    payload_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("tenant_id", "warehouse_id", "kind", "external_id")
        constraints = [
            models.UniqueConstraint(
                fields=("tenant", "warehouse", "provider", "partner_code", "kind", "external_id"),
                name="uniq_wh_doc_upstream_identity",
            ),
            models.UniqueConstraint(
                fields=("tenant", "provider", "partner_code", "kind", "external_id"),
                name="uniq_wh_doc_account_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(inbound_type__isnull=True) | models.Q(inbound_type__in=(1, 2)),
                name="chk_wh_doc_inbound_type",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="inbound")
                    | models.Q(kind="platform_shipment", inbound_type__isnull=True)
                ),
                name="chk_wh_doc_kind_inbound_type",
            ),
        ]
        indexes = [
            models.Index(fields=("tenant", "warehouse", "kind", "updated_at"), name="idx_wh_doc_scope_time"),
            models.Index(fields=("tenant", "warehouse", "reference_no"), name="idx_wh_doc_reference"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.integration_config_id and self.integration_config.tenant_id != self.tenant_id:
            errors["integration_config"] = "Configuration must belong to the document tenant."
        if self.warehouse_id and self.warehouse.tenant_id != self.tenant_id:
            errors["warehouse"] = "Warehouse must belong to the document tenant."
        if self.source_run_id:
            if self.source_run.tenant_id != self.tenant_id:
                errors["source_run"] = "Source run must belong to the document tenant."
            elif self.source_run.sync_job.integration_config_id != self.integration_config_id:
                errors["source_run"] = "Source run must use the document configuration."
        if self.kind == self.Kind.PLATFORM_SHIPMENT and self.inbound_type is not None:
            errors["inbound_type"] = "Platform shipments do not have an inbound type."
        if self.coverage == self.Coverage.TRANSFER_INBOUND_ONLY and not (
            self.kind == self.Kind.INBOUND and self.inbound_type == 2
        ):
            errors["coverage"] = "Transfer-inbound coverage requires inbound type 2."
        if self.kind == self.Kind.INBOUND and self.inbound_type == 2 and self.coverage != self.Coverage.TRANSFER_INBOUND_ONLY:
            errors["coverage"] = "Inbound type 2 must be labeled transfer-inbound-only."
        if errors:
            raise ValidationError(errors)


class WarehouseDocumentLine(ValidatedWriteModel):
    """A line in one observed document snapshot; position is snapshot-local."""

    document = models.ForeignKey(WarehouseDocument, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField()
    source_sku = models.CharField(max_length=160)
    wms_sku = models.CharField(max_length=160, blank=True, default="")
    customer_sku = models.CharField(max_length=160, blank=True, default="")
    box_no = models.CharField(max_length=160, blank=True, default="")
    customer_box_no = models.CharField(max_length=160, blank=True, default="")
    quantity = models.PositiveBigIntegerField(null=True, blank=True)
    received_quantity = models.PositiveBigIntegerField(null=True, blank=True)
    internal_sku = models.ForeignKey(
        "products.ProductSKU", on_delete=models.PROTECT, null=True, blank=True, related_name="warehouse_document_lines",
    )
    mapping_rule = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ("document_id", "position")
        constraints = [
            models.UniqueConstraint(fields=("document", "position"), name="uniq_wh_doc_line_position"),
            models.CheckConstraint(
                condition=models.Q(quantity__isnull=True) | models.Q(quantity__gte=0),
                name="chk_wh_doc_line_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(received_quantity__isnull=True) | models.Q(received_quantity__gte=0),
                name="chk_wh_doc_line_received_qty",
            ),
        ]

    def clean(self):
        super().clean()
        if self.internal_sku_id and self.internal_sku.tenant_id != self.document.tenant_id:
            raise ValidationError({"internal_sku": "SKU must belong to the document tenant."})
