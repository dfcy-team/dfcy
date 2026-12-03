from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.commerce.warehouse_document_models import WarehouseDocument, WarehouseDocumentLine
from apps.commerce.warehouse_documents import upsert_warehouse_document
from apps.integrations.models import (
    PlatformIntegrationConfig,
    SyncJob,
    SyncRun,
    WarehouseAuthorization,
    authorization_service_write,
)
from apps.masterdata.models import WarehouseMaster
from apps.tenants.models import Tenant


class WarehouseDocumentStorageTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(code="WHDOC1", name="Warehouse documents")
        self.actor = get_user_model().objects.create_user(
            username="warehouse-doc-test", tenant=self.tenant, user_type="internal", is_active=True,
        )
        self.warehouse = WarehouseMaster.objects.create(
            tenant=self.tenant, code="ru-fbs", name="RU FBS", country_code="RU",
            warehouse_type=WarehouseMaster.WarehouseType.THIRD_PARTY,
        )
        self.config = PlatformIntegrationConfig.objects.create(
            tenant=self.tenant, platform="hualei_wms", account_alias="ru-sdk", environment="production",
            platform_config={"partner_code": "S7732"}, created_by=self.actor,
        )
        with authorization_service_write():
            self.auth = WarehouseAuthorization.objects.create(
                tenant=self.tenant, integration_config=self.config, warehouse=self.warehouse,
                provider="hualei_wms", external_warehouse_code="KIT05", external_warehouse_region="RU",
                credential_id="credential-ref", status=WarehouseAuthorization.Status.ACTIVE,
                active_warehouse_binding_key="hualei:ru:kit05", created_by=self.actor, updated_by=self.actor,
            )
        self.job = SyncJob.objects.create(
            tenant=self.tenant, integration_config=self.config, warehouse_authorization=self.auth,
            resource_type="warehouse_inbound_documents",
        )
        self.run = self.make_run(1)

    def make_run(self, number, *, job=None):
        job = job or self.job
        return SyncRun.objects.create(
            tenant=job.tenant, sync_job=job, run_id=f"warehouse-doc-{number}",
            idempotency_key=f"warehouse-doc-{number}",
        )

    def document(self, **overrides):
        data = {
            "provider": "hualei_wms", "partner_code": "S7732", "kind": "inbound",
            "external_id": "IN-100", "reference_no": "REF-100", "warehouse_code": "KIT05",
            "status_code": "10", "status_name": "processing", "inbound_type": 1,
            "transfer_warehouse_code": "", "transfer_shipway_code": "", "fba_warehouse_code": "",
            "shipway_code": "", "tracking_reference_masked": "",
            "shipped": None, "created_time_raw": "2026-12-01 09:00:00", "updated_time_raw": "",
            "finished_time_raw": "", "query_reference_no": "REF-100",
            "observed_at": "2026-12-03T00:00:00Z", "coverage": "provider_document",
            "lines": [{"source_sku": "S7732-HY102-B-210", "wms_sku": "WMS-1", "quantity": None}],
        }
        data.update(overrides)
        return data

    def test_idempotent_snapshot_preserves_duplicate_lines_and_unknown_quantity(self):
        doc = self.document(lines=[
            {"source_sku": "SKU-A", "box_no": "B1", "quantity": None},
            {"source_sku": "SKU-A", "box_no": "B1", "quantity": None},
        ])
        first = upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=doc)
        reordered = dict(doc, lines=list(reversed(doc["lines"])))
        second = upsert_warehouse_document(sync_job=self.job, source_run=self.make_run(2), document=reordered)

        self.assertEqual(first["action"], "created")
        self.assertEqual(second["action"], "skipped")
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        self.assertEqual(WarehouseDocumentLine.objects.filter(document_id=first["id"]).count(), 2)
        self.assertIsNone(WarehouseDocumentLine.objects.get(document_id=first["id"], position=0).quantity)

    def test_partial_transfer_inbound_is_labeled_and_direction_mismatch_rejected(self):
        transfer = self.document(
            external_id="IN-TRANSFER", inbound_type="2", coverage="transfer_inbound_only",
            transfer_warehouse_code="KIT07",
        )
        result = upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=transfer)
        saved = WarehouseDocument.objects.get(pk=result["id"])
        self.assertEqual(saved.coverage, WarehouseDocument.Coverage.TRANSFER_INBOUND_ONLY)
        self.assertEqual(saved.transfer_warehouse_code, "KIT07")
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=self.job, source_run=self.run,
                document=self.document(external_id="IN-INVALID", coverage="transfer_inbound_only"),
            )

    def test_stale_snapshot_rejected_and_changed_snapshot_replaces_lines_atomically(self):
        result = upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=self.document())
        original_line = WarehouseDocumentLine.objects.get(document_id=result["id"])
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=self.job, source_run=self.run,
                document=self.document(observed_at="2026-12-02T00:00:00Z", status_name="stale"),
            )

        changed = self.document(
            observed_at="2026-12-03T01:00:00Z", status_name="updated",
            lines=[{"source_sku": "SKU-NEW", "quantity": 3, "received_quantity": 1}],
        )
        with patch("apps.commerce.warehouse_documents.resolve_inventory_skus", side_effect=RuntimeError("resolver failure")):
            with self.assertRaises(RuntimeError):
                upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=changed)
        self.assertTrue(WarehouseDocumentLine.objects.filter(pk=original_line.pk).exists())
        self.assertEqual(WarehouseDocument.objects.get(pk=result["id"]).status_name, "processing")

        saved_result = upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=changed)
        self.assertEqual(saved_result["action"], "updated")
        self.assertFalse(WarehouseDocumentLine.objects.filter(pk=original_line.pk).exists())
        self.assertEqual(list(WarehouseDocumentLine.objects.filter(document_id=result["id"]).values_list("quantity", flat=True)), [3])

    def test_tenant_warehouse_scope_and_quantity_types_are_enforced(self):
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=self.job, source_run=self.run, document=self.document(warehouse_code="OTHER-WH"),
            )
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=self.job, source_run=self.run,
                document=self.document(lines=[{"source_sku": "SKU", "quantity": True}]),
            )
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=self.job, source_run=self.run,
                document=self.document(lines=[{"source_sku": "SKU", "quantity": 1.5}]),
            )
        other_tenant = Tenant.objects.create(code="WHDOC2", name="Other warehouse documents")
        other_actor = get_user_model().objects.create_user(
            username="warehouse-doc-other", tenant=other_tenant, user_type="internal", is_active=True,
        )
        other_config = PlatformIntegrationConfig.objects.create(
            tenant=other_tenant, platform="hualei_wms", account_alias="other-account", created_by=other_actor,
        )
        other_job = SyncJob.objects.create(
            tenant=other_tenant, integration_config=other_config, resource_type="warehouse_inbound_documents",
        )
        other_run = self.make_run(3, job=other_job)
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(sync_job=self.job, source_run=other_run, document=self.document())
        self.assertEqual(WarehouseDocument.objects.count(), 0)

    def test_upstream_document_cannot_move_to_another_local_warehouse(self):
        upsert_warehouse_document(sync_job=self.job, source_run=self.run, document=self.document())
        other_warehouse = WarehouseMaster.objects.create(
            tenant=self.tenant, code="ru-fbo", name="RU FBO", country_code="RU",
            warehouse_type=WarehouseMaster.WarehouseType.THIRD_PARTY,
        )
        with authorization_service_write():
            other_auth = WarehouseAuthorization.objects.create(
                tenant=self.tenant, integration_config=self.config, warehouse=other_warehouse,
                provider="hualei_wms", external_warehouse_code="KIT07", external_warehouse_region="RU",
                credential_id="credential-ref", status=WarehouseAuthorization.Status.ACTIVE,
                active_warehouse_binding_key="hualei:ru:kit07", created_by=self.actor, updated_by=self.actor,
            )
        other_job = SyncJob.objects.create(
            tenant=self.tenant, integration_config=self.config, warehouse_authorization=other_auth,
            resource_type="warehouse_inbound_documents",
        )
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(
                sync_job=other_job, source_run=self.make_run(2, job=other_job),
                document=self.document(warehouse_code="KIT07"),
            )

    def test_platform_shipment_requires_future_provided_lookup_reference(self):
        job = SyncJob.objects.create(
            tenant=self.tenant, integration_config=self.config, warehouse_authorization=self.auth,
            resource_type="warehouse_platform_shipments",
        )
        run = self.make_run(4, job=job)
        shipment = self.document(
            kind="platform_shipment", external_id="FBO-100", inbound_type="",
            coverage="provider_document", query_reference_no="", shipped=False,
        )
        with self.assertRaises(ValidationError):
            upsert_warehouse_document(sync_job=job, source_run=run, document=shipment)
        shipment["query_reference_no"] = "platform-order-reference"
        result = upsert_warehouse_document(sync_job=job, source_run=run, document=shipment)
        saved = WarehouseDocument.objects.get(pk=result["id"])
        self.assertEqual(saved.query_reference_no, "platform-order-reference")
