import base64
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import override_settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.test import APITestCase

from apps.permissions.models import Permission, Role, UserRole
from apps.tenants.models import Tenant

from apps.integrations.models import InternalAPIClient, InternalAPIClientAudit, InternalAPIClientUsage
from apps.integrations.serializers import INTERNAL_API_RESOURCE_FIELDS
from apps.integrations.internal_readonly_api import READY, _source_ip
from apps.products.models import ProductColor, ProductSKU, ProductSPU
from apps.influencers.models import Influencer, OutreachTask, SampleFulfillment
from apps.masterdata.models import PlatformMaster, StoreMaster


class InternalAPIClientTests(APITestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(code="IAC01", name="Internal API tenant")
        self.other_tenant = Tenant.objects.create(code="IAC02", name="Other tenant")
        self.user = get_user_model().objects.create_user(
            username="internal-api-admin", password=None, tenant=self.tenant,
            user_type="internal", is_active=True, is_superuser=True,
        )
        self.other_user = get_user_model().objects.create_user(
            username="other-admin", password=None, tenant=self.other_tenant,
            user_type="internal", is_active=True, is_superuser=True,
        )
        self.client.force_authenticate(self.user)
        self.payload = {
            "name": "Knowledge base",
            "caller_type": "internal_system",
            "resources": ["products", "suppliers"],
            "allowed_cidrs": ["10.10.0.0/16"],
            "rate_limit_per_minute": 120,
            "page_size_limit": 200,
        }

    def create_client(self):
        response = self.client.post("/api/internal/integrations/internal-api-clients/", self.payload, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response

    def test_spu_certificate_requires_independent_approval_and_activation(self):
        import json
        from apps.integrations.management.commands.serve_spu_snapshot import authorized, snapshot
        url = "/api/internal/integrations/internal-api-clients/"
        pin = "ab" * 32
        payload = {"spu_certificate_sha256": pin}
        self.assertEqual(self.client.post(url, {**payload, "resources": ["suppliers"]}, format="json").status_code, 400)
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["data"]
        self.assertNotIn("client_secret", data)
        self.assertEqual(data["allowed_cidrs"], [])
        self.assertEqual(list(data["resources"]), ["products"])
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 400)
        target = f'{url}{data["id"]}/'
        self.assertIsNone(authorized(pin, self.tenant.id))
        self.assertEqual(self.client.patch(target, self.payload, format="json").status_code, 400)
        self.assertEqual(self.client.post(target + "review/", {"decision": "approve"}, format="json").status_code, 400)
        reviewer = get_user_model().objects.create_user(
            username="spu-reviewer", password=None, tenant=self.tenant, user_type="internal",
            is_active=True, is_superuser=True,
        )
        self.client.force_authenticate(reviewer)
        self.assertEqual(self.client.post(target + "review/", {"decision": "approve"}, format="json").status_code, 200)
        self.assertIsNone(authorized(pin, self.tenant.id))
        self.assertEqual(self.client.post(target + "status/", {"status": "active"}, format="json").status_code, 200)
        self.assertIsNotNone(authorized(pin, self.tenant.id))
        self.assertIsNone(authorized(pin, self.other_tenant.id))
        self.assertIsNone(authorized("00" * 32, self.tenant.id))
        ProductSPU.objects.create(tenant=self.tenant, spu_code="OWN", product_name="Own product")
        ProductSPU.objects.create(tenant=self.other_tenant, spu_code="OTHER", product_name="Other product")
        rows = json.loads(snapshot(pin, self.tenant.id))["items"]
        self.assertEqual([row["spu_code"] for row in rows], ["OWN"])
        self.assertNotIn("cost", rows[0])
        self.assertEqual(self.client.post(target + "status/", {"status": "disabled"}, format="json").status_code, 200)
        self.assertIsNone(snapshot(pin, self.tenant.id))
        self.assertIsNone(authorized(pin, self.tenant.id))

    def test_create_returns_secret_once_and_only_hash_is_persisted(self):
        response = self.create_client()
        data = response.json()["data"]
        secret = data["client_secret"]
        obj = InternalAPIClient.objects.get(pk=data["id"])
        self.assertTrue(check_password(secret, obj.secret_hash))
        self.assertNotEqual(secret, obj.secret_hash)
        self.assertNotIn(secret, str(self.client.get("/api/internal/integrations/internal-api-clients/").json()))
        self.assertNotIn(secret, str(self.client.get(f"/api/internal/integrations/internal-api-clients/{obj.pk}/").json()))
        self.assertEqual(obj.audit_logs.get().action, "created")
        self.assertEqual(set(obj.resources["products"]), INTERNAL_API_RESOURCE_FIELDS["products"])
        self.assertEqual(set(obj.resources["suppliers"]), INTERNAL_API_RESOURCE_FIELDS["suppliers"])

    def test_update_status_rotation_and_audit_are_closed_loop(self):
        obj_id = self.create_client().json()["data"]["id"]
        updated = self.client.patch(
            f"/api/internal/integrations/internal-api-clients/{obj_id}/",
            {"page_size_limit": 50, "resources": ["purchase_orders"]}, format="json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        disabled = self.client.post(
            f"/api/internal/integrations/internal-api-clients/{obj_id}/status/", {"status": "disabled"}, format="json"
        )
        self.assertEqual(disabled.status_code, 200, disabled.content)
        rotated = self.client.post(
            f"/api/internal/integrations/internal-api-clients/{obj_id}/rotate/", {},
            format="json", HTTP_IDEMPOTENCY_KEY="rotation-1",
        )
        self.assertEqual(rotated.status_code, 200, rotated.content)
        secret = rotated.json()["data"]["client_secret"]
        replay = self.client.post(
            f"/api/internal/integrations/internal-api-clients/{obj_id}/rotate/", {},
            format="json", HTTP_IDEMPOTENCY_KEY="rotation-1",
        )
        self.assertIsNone(replay.json()["data"]["client_secret"])
        self.assertTrue(replay.json()["data"]["idempotent_replay"])
        obj = InternalAPIClient.objects.get(pk=obj_id)
        self.assertTrue(check_password(secret, obj.secret_hash))
        audit = self.client.get(f"/api/internal/integrations/internal-api-clients/{obj_id}/audit/")
        self.assertEqual(audit.status_code, 200, audit.content)
        self.assertEqual({item["action"] for item in audit.json()["data"]["items"]}, {"created", "updated", "secret_rotated"})

    def test_cross_tenant_detail_actions_and_audit_are_404(self):
        obj_id = self.create_client().json()["data"]["id"]
        self.client.force_authenticate(self.other_user)
        for method, suffix, payload in (
            (self.client.get, "", None),
            (self.client.patch, "", {"name": "stolen"}),
            (self.client.post, "status/", {"status": "disabled"}),
            (self.client.post, "rotate/", {"operation_id": "x"}),
            (self.client.get, "audit/", None),
        ):
            response = method(f"/api/internal/integrations/internal-api-clients/{obj_id}/{suffix}", payload, format="json") if payload is not None else method(f"/api/internal/integrations/internal-api-clients/{obj_id}/{suffix}")
            self.assertEqual(response.status_code, 404, response.content)

    def test_resource_cidr_and_limits_are_strictly_validated(self):
        bad_payloads = [
            {**self.payload, "caller_type": "knowledge_base"},
            {**self.payload, "resources": ["unknown"]},
            {**self.payload, "resources": {"products": ["password"]}},
            {**self.payload, "resources": []},
            {**self.payload, "allowed_cidrs": ["10.0.0.1/24"]},
            {**self.payload, "page_size_limit": 1001},
            {**self.payload, "rate_limit_per_minute": 0},
        ]
        for payload in bad_payloads:
            response = self.client.post("/api/internal/integrations/internal-api-clients/", payload, format="json")
            self.assertEqual(response.status_code, 400, response.content)

    def test_cidr_rejection_includes_field_detail_and_existing_knowledge_base_can_be_converted(self):
        response = self.client.post(
            "/api/internal/integrations/internal-api-clients/",
            {**self.payload, "allowed_cidrs": ["27.154.92.0/16"]}, format="json",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("allowed_cidrs", response.json()["data"])

        legacy = InternalAPIClient.objects.create(
            tenant=self.tenant, created_by=self.user, updated_by=self.user,
            name="Legacy knowledge base", caller_type="knowledge_base",
            client_id="intapi_legacy", resources={"products": ["id"]},
            allowed_cidrs=["10.20.0.0/16"],
        )
        updated = self.client.patch(
            f"/api/internal/integrations/internal-api-clients/{legacy.pk}/",
            {"caller_type": "internal_system"}, format="json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.json()["data"]["caller_type"], "internal_system")
        self.assertEqual(updated.json()["data"]["resources"]["products"], ["id"])

    def test_legacy_field_list_is_accepted_but_updated_block_uses_all_readable_fields(self):
        response = self.client.post(
            "/api/internal/integrations/internal-api-clients/",
            {**self.payload, "resources": {"products": ["id"]}}, format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(set(response.json()["data"]["resources"]["products"]), INTERNAL_API_RESOURCE_FIELDS["products"])

    def test_extended_business_resource_catalog_is_supported(self):
        resources = [
            "platform_products", "stores", "warehouses", "supplier_shipments", "sales_orders",
            "sales_returns", "inventory_snapshots", "shipments", "influencers", "outreach_tasks",
            "sample_fulfillments", "product_details", "product_mappings", "product_costs",
            "advertising_overview", "advertising_performance", "advertising_reconciliation",
            "product_research", "finance_imports", "analytics_overview", "basic_reports",
            "approval_records", "rpa_runs",
        ]
        response = self.client.post(
            "/api/internal/integrations/internal-api-clients/",
            {**self.payload, "name": "Extended reader", "resources": resources},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        saved_resources = response.json()["data"]["resources"]
        self.assertEqual(set(saved_resources), set(resources))
        for resource in resources:
            self.assertEqual(set(saved_resources[resource]), INTERNAL_API_RESOURCE_FIELDS[resource])

    def test_permissions_fail_closed_without_scope_and_machine_auth(self):
        limited = get_user_model().objects.create_user(
            username="limited-internal-api", password=None, tenant=self.tenant,
            user_type="internal", is_active=True,
        )
        role = Role.objects.create(tenant=self.tenant, name="Internal API viewer", code="internal-api-viewer")
        role.permissions.add(Permission.objects.get(code="integrations.internal_api_client.view"))
        UserRole.objects.create(tenant=self.tenant, user=limited, role=role)
        self.client.force_authenticate(limited)
        self.assertEqual(self.client.get("/api/internal/integrations/internal-api-clients/").status_code, 403)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get("/api/internal-readonly/v1/products/").status_code, 401)

    def test_separate_review_then_enable_and_tenant_scoped_read(self):
        created = self.create_client().json()["data"]
        client_id = created["id"]
        self.assertEqual(created["status"], "disabled")
        self.assertEqual(created["approval_status"], "pending")
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        url = "/api/internal-readonly/v1/products/"
        self.assertEqual(self.client.get(url, **header).status_code, 401)
        self.assertEqual(self.client.post(f"/api/internal/integrations/internal-api-clients/{client_id}/status/", {"status": "active"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/internal/integrations/internal-api-clients/{client_id}/review/", {"decision": "approve"}, format="json").status_code, 400)
        reviewer = get_user_model().objects.create_user(username="independent-reviewer", password=None, tenant=self.tenant, user_type="internal", is_active=True, is_superuser=True)
        self.client.force_authenticate(reviewer)
        approved = self.client.post(f"/api/internal/integrations/internal-api-clients/{client_id}/review/", {"decision": "approve"}, format="json")
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(approved.json()["data"]["status"], "disabled")
        self.client.force_authenticate(self.user)
        enabled = self.client.post(f"/api/internal/integrations/internal-api-clients/{client_id}/status/", {"status": "active"}, format="json")
        self.assertEqual(enabled.status_code, 200, enabled.content)
        ProductSPU.objects.create(tenant=self.tenant, spu_code="OWN", product_name="Own product")
        ProductSPU.objects.create(tenant=self.other_tenant, spu_code="OTHER", product_name="Other product")
        response = self.client.get(url, **header)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([item["spu_code"] for item in response.json()["data"]["items"]], ["OWN"])
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION=header["HTTP_AUTHORIZATION"], REMOTE_ADDR="8.8.8.8").status_code, 401)
        self.assertEqual(self.client.post(url, {}, format="json", **header).status_code, 405)
        self.assertEqual(self.client.get("/api/internal-readonly/v1/product_costs/", **header).status_code, 403)
        changed = self.client.patch(f"/api/internal/integrations/internal-api-clients/{client_id}/", {"name": "Renamed reader"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.json()["data"]["approval_status"], "pending")
        self.assertEqual(self.client.get(url, **header).status_code, 401)

    def test_secret_rotation_does_not_let_config_editor_approve_their_changes(self):
        client_id = self.create_client().json()["data"]["id"]
        editor = get_user_model().objects.create_user(
            username="config-editor", password=None, tenant=self.tenant,
            user_type="internal", is_active=True, is_superuser=True,
        )
        rotator = get_user_model().objects.create_user(
            username="credential-rotator", password=None, tenant=self.tenant,
            user_type="internal", is_active=True, is_superuser=True,
        )
        url = f"/api/internal/integrations/internal-api-clients/{client_id}/"
        self.client.force_authenticate(editor)
        self.assertEqual(self.client.patch(url, {"name": "Edited configuration"}, format="json").status_code, 200)
        self.client.force_authenticate(rotator)
        self.assertEqual(self.client.post(url + "rotate/", {}, format="json", HTTP_IDEMPOTENCY_KEY="rotation-after-edit").status_code, 200)
        self.client.force_authenticate(editor)
        self.assertEqual(self.client.post(url + "review/", {"decision": "approve"}, format="json").status_code, 400)
        self.assertEqual(InternalAPIClient.objects.get(pk=client_id).approval_status, "pending")

    def test_read_limit_is_enforced_and_capability_catalog_is_not_data(self):
        created = self.create_client().json()["data"]
        obj = InternalAPIClient.objects.get(pk=created["id"])
        obj.approval_status = "approved"
        obj.status = "active"
        obj.rate_limit_per_minute = 1
        obj.page_size_limit = 1
        obj.save()
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        url = "/api/internal-readonly/v1/products/"
        self.assertEqual(self.client.get(url + "?limit=2", **header).status_code, 400)
        self.assertEqual(self.client.get(url + "?limit=1", **header).status_code, 200)
        self.assertEqual(self.client.get(url + "?limit=1", **header).status_code, 429)

    def test_capabilities_mark_unpublished_blocks_pending(self):
        response = self.client.get("/api/internal-readonly/v1/capabilities/")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertIn("products", [item["code"] for item in data["ready_resources"]])
        self.assertIn("advertising_reconciliation", data["pending_resources"])
        self.assertIn("advertising_performance", [item["code"] for item in data["ready_resources"]])
        supply_v2 = {
            "supplier_prices_v2", "freight_companies_v2", "supply_purchase_orders_v2",
            "supply_supplier_shipments_v2", "supply_logistics_batches_v2", "supply_costs_v2",
            "supply_notifications_v2", "supply_number_rules_v2", "supply_dashboard_v2",
        }
        self.assertTrue(supply_v2.issubset(data["pending_resources"]))
        self.assertTrue(supply_v2.isdisjoint(item["code"] for item in data["ready_resources"]))
        self.assertIn("实际扣费账单", data["pending_reasons"]["advertising_reconciliation"])

    def test_supply_dashboard_selection_stays_pending_and_fails_closed_before_reads(self):
        self.assertIn("supply_dashboard_v2", INTERNAL_API_RESOURCE_FIELDS)
        self.assertNotIn("supply_dashboard_v2", READY)
        self.payload["resources"] = ["supply_dashboard_v2"]
        created = self.create_client().json()["data"]
        obj = InternalAPIClient.objects.get(pk=created["id"])
        obj.approval_status = InternalAPIClient.ApprovalStatus.APPROVED
        obj.status = InternalAPIClient.Status.ACTIVE
        obj.save(update_fields=["approval_status", "status", "updated_at"])
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}

        with CaptureQueriesContext(connection) as queries:
            with patch("apps.integrations.internal_readonly_api._consume_limit") as consume_limit:
                response = self.client.get("/api/internal-readonly/v1/supply_dashboard_v2/", **header)

        self.assertEqual(response.status_code, 404, response.content)
        consume_limit.assert_not_called()
        self.assertEqual(InternalAPIClientUsage.objects.filter(client=obj).count(), 0)
        self.assertFalse(any("supply_chain_" in query["sql"] for query in queries.captured_queries))

    def test_legacy_domain_field_lists_normalize_to_complete_current_blocks(self):
        self.payload["resources"] = {
            "sales_orders": ["id", "order_number", "updated_at"],
            "inventory_workbench": ["id", "sku", "available_quantity"],
            "finance_analytics": ["id", "period", "amount"],
            "advertising_overview": ["id", "spend", "attributed_sales"],
        }
        data = self.create_client().json()["data"]
        for code, fields in data["resources"].items():
            self.assertEqual(set(fields), set(READY[code][1]), code)
        self.assertNotIn("order_number", data["resources"]["sales_orders"])
        self.assertIn("external_order_id", data["resources"]["sales_orders"])

    def test_product_images_return_absolute_urls_with_tenant_isolation(self):
        self.payload["resources"] = ["products", "product_details"]
        created = self.create_client().json()["data"]
        obj = InternalAPIClient.objects.get(pk=created["id"])
        obj.approval_status = "approved"
        obj.status = "active"
        obj.save()
        own = ProductSPU.objects.create(tenant=self.tenant, spu_code="IMAGE", legacy_spu_code="OLD-SPU", product_name="Image")
        other = ProductSPU.objects.create(tenant=self.other_tenant, spu_code="OTHERIMAGE", product_name="Other")
        ProductSKU.objects.bulk_create([
            ProductSKU(tenant=self.tenant, spu=own, sku_code="LOCAL", legacy_sku_code="OLD-SKU", image_url="/media/product-images/example.jpg"),
            ProductSKU(tenant=self.tenant, spu=own, sku_code="REMOTE", image_url="https://images.example.com/product.jpg"),
            ProductSKU(tenant=self.tenant, spu=own, sku_code="EMPTY", image_url=None),
            ProductSKU(tenant=self.tenant, spu=own, sku_code="INVALID", image_url="file:///etc/passwd"),
            ProductSKU(tenant=self.other_tenant, spu=other, sku_code="OTHER", image_url="/media/product-images/other.jpg"),
        ])
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        url = "/api/internal-readonly/v1/product_details/"
        response = self.client.get(url, secure=True, **header)
        self.assertEqual(response.status_code, 200, response.content)
        images = {row["sku_code"]: row["image_url"] for row in response.json()["data"]["items"]}
        self.assertEqual(images, {"LOCAL": "https://testserver/media/product-images/example.jpg", "REMOTE": "https://images.example.com/product.jpg", "EMPTY": None, "INVALID": None})
        self.assertEqual(next(row for row in response.json()["data"]["items"] if row["sku_code"] == "LOCAL")["legacy_sku_code"], "OLD-SKU")
        products = self.client.get("/api/internal-readonly/v1/products/", **header).json()["data"]["items"]
        self.assertEqual([(row["spu_code"], row["legacy_spu_code"]) for row in products], [("IMAGE", "OLD-SPU")])
        capabilities = self.client.get("/api/internal-readonly/v1/capabilities/").json()["data"]["ready_resources"]
        self.assertIn("image_url", next(row["fields"] for row in capabilities if row["code"] == "product_details"))
        self.assertEqual(self.client.get(url).status_code, 401)

    def test_new_read_blocks_have_explicit_tenant_scoped_projections(self):
        from apps.integrations.readonly_domains import CONTRACTS
        for code, (model, fields) in READY.items():
            if code in CONTRACTS:
                # Child and aggregate contracts have query-level parent tenant
                # gates/annotations, verified by the four-domain API tests.
                self.assertEqual(fields[0], "id", code)
                self.assertFalse({"secret_hash", "contact_phone", "contact_email", "payload_hash", "data", "details"} & set(fields), code)
                continue
            self.assertTrue(any(field.name == "tenant" for field in model._meta.fields), code)
            available = {name for field in model._meta.fields for name in (field.name, field.attname)}
            if code == "product_costs":
                available.update({"spu_id", "sku_code", "legacy_sku_code", "spu_code", "legacy_spu_code", "product_name", "warehouse_code", "warehouse_name", "warehouse_country_code"})
            self.assertTrue(set(fields) <= available, code)
            self.assertEqual(fields[0], "id", code)
            self.assertFalse({"secret_hash", "contact_phone", "contact_email", "payload_hash"} & set(fields), code)
        self.assertIn("product_mappings", READY)
        self.assertIn("inventory_snapshots", READY)
        self.assertIn("advertising_performance", READY)
        self.assertNotIn("advertising_reconciliation", READY)
        self.assertIn("product_costs", READY)

    def test_new_read_block_enforces_tenant_authorization_and_get_only(self):
        self.payload["resources"] = ["product_colors"]
        created = self.create_client().json()["data"]
        obj = InternalAPIClient.objects.get(pk=created["id"])
        obj.approval_status = "approved"
        obj.status = "active"
        obj.save()
        ProductColor.objects.create(tenant=self.tenant, code="RED", name="Red")
        ProductColor.objects.create(tenant=self.other_tenant, code="BLUE", name="Blue")
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        url = "/api/internal-readonly/v1/product_colors/"
        response = self.client.get(url, **header)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([row["code"] for row in response.json()["data"]["items"]], ["RED"])
        self.assertEqual(self.client.get("/api/internal-readonly/v1/product_attributes/", **header).status_code, 403)
        self.assertEqual(self.client.post(url, {}, format="json", **header).status_code, 405)

    def test_each_new_read_block_has_a_working_authorized_route(self):
        new_codes = [
            "product_attributes", "product_colors", "product_mappings", "product_bundles",
            "platform_products", "product_research", "development_projects", "purchase_orders",
            "sales_orders", "sales_returns", "inventory_snapshots", "influencers",
            "outreach_tasks", "sample_fulfillments",
        ]
        self.payload["resources"] = new_codes
        created = self.create_client().json()["data"]
        obj = InternalAPIClient.objects.get(pk=created["id"])
        obj.approval_status = "approved"
        obj.status = "active"
        obj.save()
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        header = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        for code in new_codes:
            with self.subTest(code=code):
                response = self.client.get(f"/api/internal-readonly/v1/{code}/", **header)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["data"]["resource"], code)

    def test_outreach_and_fulfillment_reads_exclude_deleted_before_pagination(self):
        self.payload["resources"] = ["outreach_tasks", "sample_fulfillments"]
        created = self.create_client().json()["data"]
        client = InternalAPIClient.objects.get(pk=created["id"])
        client.approval_status = "approved"
        client.status = "active"
        client.save()
        platform = PlatformMaster.objects.create(tenant=self.tenant, code="READ", name="Read", platform_type="tiktok")
        store = StoreMaster.objects.create(tenant=self.tenant, platform=platform, code="READ", name="Read", country_code="PH", currency="PHP")
        influencer = Influencer.objects.create(tenant=self.tenant, code="READ", name="Read", platform="tiktok")
        task = OutreachTask.objects.create(tenant=self.tenant, task_no="READ-1", store=store, owner=self.user, dispatcher=self.user)
        other_task = OutreachTask.objects.create(tenant=self.other_tenant, task_no="READ-X", store=StoreMaster.objects.create(tenant=self.other_tenant, platform=PlatformMaster.objects.create(tenant=self.other_tenant, code="OTHER", name="Other", platform_type="tiktok"), code="OTHER", name="Other", country_code="PH", currency="PHP"), owner=self.other_user, dispatcher=self.other_user)
        deleted_task = OutreachTask.objects.create(tenant=self.tenant, task_no="READ-2", store=store, owner=self.user, dispatcher=self.user)
        OutreachTask._base_manager.filter(pk=deleted_task.pk).update(is_deleted=True)
        live_task = OutreachTask.objects.create(tenant=self.tenant, task_no="READ-3", store=store, owner=self.user, dispatcher=self.user)
        samples = [
            SampleFulfillment.objects.create(tenant=self.tenant, fulfillment_no=f"READ-{i}", request_key=f"READ-{i}", request_hash="a" * 64, influencer=influencer, store=store, owner=self.user)
            for i, deleted in enumerate((False, True, False), start=1)
        ]
        SampleFulfillment._base_manager.filter(pk=samples[1].pk).update(is_deleted=True)
        SampleFulfillment.objects.create(tenant=self.other_tenant, fulfillment_no="READ-X", request_key="READ-X", request_hash="b" * 64, influencer=Influencer.objects.create(tenant=self.other_tenant, code="OTHER", name="Other", platform="tiktok"), store=other_task.store, owner=self.other_user)
        credential = base64.b64encode(f'{created["client_id"]}:{created["client_secret"]}'.encode()).decode()
        headers = {"HTTP_AUTHORIZATION": f"Basic {credential}", "REMOTE_ADDR": "10.10.1.2"}
        for resource, expected in (("outreach_tasks", [task.pk, live_task.pk]), ("sample_fulfillments", [samples[0].pk, samples[2].pk])):
            with self.subTest(resource=resource):
                first = self.client.get(f"/api/internal-readonly/v1/{resource}/?limit=1", **headers).json()["data"]
                second = self.client.get(f"/api/internal-readonly/v1/{resource}/?limit=1&cursor={first['next_cursor']}", **headers).json()["data"]
                self.assertEqual([first["items"][0]["id"], second["items"][0]["id"]], expected)
                self.assertFalse(second["has_more"])

    def test_forwarded_ip_only_from_explicitly_trusted_proxy(self):
        request = type("Request", (), {"META": {"REMOTE_ADDR": "8.8.8.8", "HTTP_X_FORWARDED_FOR": "10.10.1.2"}})()
        self.assertEqual(str(_source_ip(request)), "8.8.8.8")
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        with override_settings(INTERNAL_READONLY_TRUSTED_PROXY_CIDRS=["127.0.0.1/32"]):
            self.assertEqual(str(_source_ip(request)), "10.10.1.2")

    def test_audit_records_are_immutable(self):
        obj_id = self.create_client().json()["data"]["id"]
        audit = InternalAPIClientAudit.objects.get(client_id=obj_id)
        audit.action = "tampered"
        with self.assertRaises(DjangoValidationError):
            audit.save()
        with self.assertRaises(DjangoValidationError):
            audit.delete()
        with self.assertRaises(DjangoValidationError):
            InternalAPIClientAudit.objects.filter(pk=audit.pk).update(action="tampered")
