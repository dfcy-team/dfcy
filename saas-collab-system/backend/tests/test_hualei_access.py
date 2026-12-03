from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.tenants.models import Tenant
from apps.masterdata.models import PlatformMaster, WarehouseMaster
from apps.integrations import hualei_access
from apps.integrations.adapters import get_adapter_for_config, DisabledProductionAdapter
from apps.integrations.hualei_inventory import HualeiInventoryAdapter
from apps.integrations.models import WarehouseAuthorization, PlatformIntegrationConfig, IntegrationAuditLog
from apps.integrations.models import SyncJob, SyncRun
from apps.commerce.models import InventorySnapshot
from apps.integrations.platform_capabilities import supports_resource


class HualeiAccessTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(code="hualei-test", name="Test")
        self.actor = get_user_model().objects.create(username="hualei-test", tenant=self.tenant)
        self.platform = PlatformMaster.objects.create(tenant=self.tenant, code="HUALEI", name="华磊",
            platform_type="warehouse_third_party", warehouse_connector_state="selected", warehouse_connector_key="hualei_wms")
        self.warehouse = WarehouseMaster.objects.create(tenant=self.tenant, code="TEST-RU-FBS", name="FBS",
            country_code="RU", warehouse_type="third_party", service_platform=self.platform)
        self.payload = {"partner_code": "TEST123", "api_key": "synthetic-secret-only", "external_warehouse_code": "KIT05",
                        "version": 0, "idempotency_key": "hualei-save-test-001"}
        self.custody = Mock()
        self.custody.store_secrets.return_value = self.custody.rotate_secrets.return_value = {
            "credential_id": "test-custody-secret-ref", "token_id": "test-custody-token-ref", "reference_version": 1}

    def invoke(self, payload=None, *, allowed=True, check=False, warehouse=None):
        request = APIRequestFactory().post("/", payload or {}, format="json")
        force_authenticate(request, self.actor)
        with patch.object(hualei_access, "check_user_permission", return_value=allowed), \
             patch.object(hualei_access, "integration_values_allowed", return_value=allowed), \
             patch("apps.integrations.credential_service.get_custody_backend", return_value=self.custody):
            endpoint = hualei_access.check_connection if check else hualei_access.access
            return endpoint(request, pk=(warehouse or self.warehouse).pk)

    def test_save_custody_and_single_binding_keeps_sync_disabled(self):
        response = self.invoke(self.payload)
        self.assertEqual(response.status_code, 200, response.data)
        binding = WarehouseAuthorization.objects.get(status="active")
        config = binding.integration_config
        self.assertEqual(binding.external_warehouse_code, "KIT05")
        self.assertEqual(config.contract_version, "hualei.v2.4")
        self.assertEqual(binding.validation_status, "pending")
        self.assertFalse(config.network_enabled or config.sync_read_enabled or config.sync_write_enabled)
        self.custody.store_secrets.assert_called_once()
        for value in (response.data, config.platform_config, list(IntegrationAuditLog.objects.values("masked_detail"))):
            self.assertNotIn("synthetic-secret-only", str(value))

    def test_three_bindings_have_distinct_local_identity(self):
        for index, code in enumerate(("KIT05", "KIT07", "KIT09")):
            warehouse = self.warehouse if index == 0 else WarehouseMaster.objects.create(
                tenant=self.tenant, code=f"TEST-RU-{index}", name=code, country_code="RU",
                warehouse_type="third_party", service_platform=self.platform)
            response = self.invoke({**self.payload, "external_warehouse_code": code,
                "idempotency_key": f"hualei-three-test-{index}"}, warehouse=warehouse)
            self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(WarehouseAuthorization.objects.filter(status="active").count(), 3)
        self.assertEqual(PlatformIntegrationConfig.objects.count(), 3)

    def test_permission_denial_never_stores_credentials(self):
        self.assertEqual(self.invoke(self.payload, allowed=False).status_code, 403)
        self.custody.store_secrets.assert_not_called()
        self.assertFalse(PlatformIntegrationConfig.objects.exists())

    def test_shared_configuration_cannot_be_bound_to_second_warehouse(self):
        from apps.integrations.warehouse_authorization_service import bind_warehouse_authorization
        from rest_framework.exceptions import ValidationError
        self.invoke(self.payload)
        binding = WarehouseAuthorization.objects.get(status="active")
        warehouse = WarehouseMaster.objects.create(tenant=self.tenant, code="TEST-RU-FBO", name="FBO",
            country_code="RU", warehouse_type="third_party", service_platform=self.platform)
        with self.assertRaises(ValidationError):
            bind_warehouse_authorization(actor=self.actor, warehouse=warehouse,
                integration_config=binding.integration_config, external_warehouse_code="KIT07")
        self.assertEqual(WarehouseAuthorization.objects.filter(status="active").count(), 1)

    def test_reauthorization_preserves_old_configuration_and_audit(self):
        from apps.integrations.warehouse_authorization_service import revoke_warehouse_authorization
        self.invoke(self.payload)
        binding = WarehouseAuthorization.objects.get(status="active")
        old_config_id = binding.integration_config_id
        revoke_warehouse_authorization(actor=self.actor, authorization=binding)
        response = self.invoke({**self.payload, "idempotency_key": "hualei-rebind-test-002"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(PlatformIntegrationConfig.objects.filter(pk=old_config_id).exists())
        self.assertEqual(WarehouseAuthorization.objects.filter(status="active").count(), 1)
        self.assertEqual(WarehouseAuthorization.objects.filter(status="revoked").count(), 1)

    def test_resource_scoped_permissions_are_checked_as_inventory(self):
        request = APIRequestFactory().post("/", self.payload, format="json")
        force_authenticate(request, self.actor)
        with patch.object(hualei_access, "check_user_permission", return_value=True), \
             patch.object(hualei_access, "integration_values_allowed", side_effect=lambda *a, **kw: kw.get("resource_type") == "inventory_snapshot"), \
             patch("apps.integrations.credential_service.get_custody_backend", return_value=self.custody):
            response = hualei_access.access(request, pk=self.warehouse.pk)
        self.assertEqual(response.status_code, 200, response.data)

    def test_foreign_tenant_cannot_be_configured(self):
        other = Tenant.objects.create(code="hualei-other", name="Other")
        warehouse = WarehouseMaster.objects.create(tenant=other, code="OTHER", name="Other", country_code="RU")
        self.assertEqual(self.invoke(self.payload, warehouse=warehouse).status_code, 404)
        self.custody.store_secrets.assert_not_called()

    def test_missing_key_or_multiwarehouse_code_rejected(self):
        for changes in ({"api_key": ""}, {"external_warehouse_code": "KIT05,KIT07"}):
            self.assertEqual(self.invoke({**self.payload, **changes}).status_code, 400)
        self.assertFalse(PlatformIntegrationConfig.objects.exists())

    def test_connection_check_verifies_exact_warehouse_without_import(self):
        self.invoke(self.payload)
        with patch("apps.integrations.hualei_wms.HualeiWmsClient") as client:
            client.return_value.discover_warehouses.return_value = [{"code": "KIT05", "name": "FBS"}]
            client.return_value.fetch_inventory.return_value = []
            response = self.invoke(check=True)
        self.assertEqual(response.status_code, 200, response.data)
        binding = WarehouseAuthorization.objects.get(status="active")
        self.assertEqual(binding.validation_status, "verified")
        self.assertFalse(binding.integration_config.sync_read_enabled)
        self.assertTrue(client.call_args.kwargs["verification_only"])

    def test_mismatching_warehouse_does_not_query_inventory(self):
        self.invoke(self.payload)
        with patch("apps.integrations.hualei_wms.HualeiWmsClient") as client:
            client.return_value.discover_warehouses.return_value = [{"code": "KIT07", "name": "FBO"}]
            response = self.invoke(check=True)
            client.return_value.fetch_inventory.assert_not_called()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(WarehouseAuthorization.objects.get(status="active").validation_status, "failed")

    def test_nonempty_snapshot_persists_and_replays_without_cross_warehouse_merge(self):
        import uuid
        self.invoke(self.payload)
        binding = WarehouseAuthorization.objects.get(status="active")
        job = SyncJob.objects.create(tenant=self.tenant, integration_config=binding.integration_config,
            warehouse_authorization=binding, resource_type="inventory_snapshot")
        run = SyncRun.objects.create(tenant=self.tenant, sync_job=job, run_id=uuid.uuid4(), idempotency_key="hualei-run-test")
        adapter = HualeiInventoryAdapter(binding.integration_config)
        binding.validation_status = "verified"
        from django.utils import timezone
        binding.last_verified_at = timezone.now()
        binding.save(update_fields=["validation_status", "last_verified_at"])
        adapter.client = Mock()
        adapter.client.fetch_inventory.return_value = [{"sku": "S7732-TEST", "warehouseCode": "KIT05", "availableQty": 5,
            "frozenQty": 2, "onloadQty": 3, "onShelfQty": 4}]
        adapter.validate_configuration(job)
        adapter.bind_run(run)
        page = adapter.fetch_page(job)
        self.assertEqual(page["next_cursor"], "")
        payload = adapter.normalize_record(page["records"][0])
        adapter.persist_records(job, [payload])
        self.assertEqual(InventorySnapshot.objects.count(), 1)

        record = InventorySnapshot.objects.get()
        self.assertEqual(record.warehouse_id, self.warehouse.pk)
        self.assertEqual(record.available_qty, 5)
        self.assertNotIn("on_hand_qty", record.provided_quantity_fields)
        adapter.persist_records(job, [payload])
        self.assertEqual(InventorySnapshot.objects.count(), 1)

    def test_provider_choices_migration_emits_no_schema_changes(self):
        import importlib
        from django.apps import apps
        from django.db import connection
        if connection.vendor != "mysql":
            self.skipTest("Physical schema comparison is verified on MySQL.")
        migration = importlib.import_module("apps.integrations.migrations.0073_hualei_wms_platform").Migration
        with connection.schema_editor(collect_sql=True, atomic=False) as editor:
            for operation in migration.operations:
                model = apps.get_model("integrations", operation.model_name)
                new_field = model._meta.get_field(operation.name)
                old_field = new_field.clone()
                old_field.set_attributes_from_name(new_field.name)
                old_field.model = model
                old_field.choices = [item for item in new_field.choices if item[0] != "hualei_wms"]
                editor.alter_field(model, old_field, new_field)
        self.assertEqual(editor.collected_sql, [])


class HualeiAdapterTests(SimpleTestCase):
    def test_dispatch_inventory_only(self):
        config = SimpleNamespace(platform="hualei_wms", environment="production", platform_config={})
        self.assertIsInstance(get_adapter_for_config(config, "inventory_snapshot"), HualeiInventoryAdapter)
        self.assertIsInstance(get_adapter_for_config(config, "warehouse_order_lookup"), DisabledProductionAdapter)
        self.assertFalse(supports_resource("hualei_wms", "inbound", "live_readonly"))

    def test_quantities_preserve_missing_total_and_local_warehouse(self):
        adapter = HualeiInventoryAdapter(SimpleNamespace(platform_config={}))
        adapter.warehouse_authorization = SimpleNamespace(warehouse_id=42, external_warehouse_code="KIT07",
                                                         warehouse=SimpleNamespace(country_code="RU"))
        row = adapter.normalize_record({"sku": "TEST-SKU", "warehouseCode": "KIT07", "availableQty": 5,
            "frozenQty": 2, "onloadQty": 3, "onShelfQty": 4, "_snapshot_at_utc": "2026-12-03T03:00:00+00:00"})
        self.assertEqual(row["warehouse_id"], "42")
        self.assertEqual(row["available_qty"], 5)
        self.assertNotIn("on_hand_qty", row["provided_quantity_fields"])
        self.assertNotIn("defective_qty", row["provided_quantity_fields"])
