from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.lazada_flash import lazada_execution as bridge
from apps.tenants.models import Tenant


class BridgeTests(TestCase):
    def setUp(self):
        tenant = Tenant.objects.create(code="bridge", name="Example")
        self.store = SimpleNamespace(pk=3, tenant_id=tenant.pk, code="PH")
        self.user = SimpleNamespace(pk=4)
        self.slot = dict(start="2030-12-24 12:00:00", end="2030-12-24 18:00:00", action="check",
                         activity_ids=["9"])
        self.rows = [dict(item_id="1", sku_id=str(i), price="10.00", sku_quantity=5) for i in range(292)]
        self.begin = dict(op="begin", store="PH", source="8", action="check", targets=["9"],
                          count=292, discount=5, stock=5, start=self.slot["start"])
        for name in ("lazada_store", "visible_stores", "authorization", "audit", "plan",
                     "scheduled_activities", "LazadaReadonlyClient"):
            mock = self.enterContext(patch.object(bridge, name))
            setattr(self, name, mock)
        self.lazada_store.return_value = self.store
        self.authorization.return_value = SimpleNamespace(region="PH", integration_config=None)
        self.plan.return_value = dict(slot=self.slot, source="8", store="PH", discount=5, stock=5,
                                      rows=self.rows, version=1)
        self.scheduled_activities.return_value = [(None, None, "NOT_START", "9")]
        self.item = dict(id=9, period_start_time=self.slot["start"], period_end_time=self.slot["end"],
                         status="NOT_START", sku_model_list=self.rows)
        self.LazadaReadonlyClient.return_value._request.return_value = dict(success=True, data=self.item)

    def post(self, **data):
        return bridge.LazadaExecution().post(SimpleNamespace(user=self.user, data=data), 3).data["data"]

    @override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=False)
    def test_preview_only(self):
        self.assertIn("ticket", self.post(**dict(self.begin, op="preview")))
        for op in ("begin", "enqueue", "guard"):
            with self.assertRaises(PermissionDenied):
                self.post(**dict(self.begin, op=op))
        self.assertFalse(bridge.RPATask.objects.exists())

    @override_settings(FLASH_SALES_LIVE_ENABLED=False)
    def test_disabled(self):
        with self.assertRaises(PermissionDenied):
            self.post(**self.begin)

    @override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=True)
    def test_lock_guard_and_verify(self):
        self.begin["ticket"] = self.post(**dict(self.begin, op="preview"))["ticket"]
        key = self.post(**self.begin)["task_id"]
        with self.assertRaises(ValidationError):
            self.post(**self.begin)
        self.assertEqual(self.post(op="guard", task_id=key), self.slot)
        self.plan.return_value["stock"] = 6
        with self.assertRaises(ValidationError):
            self.post(op="guard", task_id=key)
        self.assertEqual(self.post(op="finish", task_id=key, id="9", outcome="verified")["outcome"], "verified")

    @override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=True)
    def test_wrong_count_and_false_success(self):
        self.begin["ticket"] = self.post(**dict(self.begin, op="preview"))["ticket"]
        with self.assertRaises(ValidationError):
            self.post(**dict(self.begin, count=298))
        key = self.post(**self.begin)["task_id"]
        self.item["sku_model_list"] = self.rows[:1]
        self.assertEqual(self.post(op="finish", task_id=key, id="9", outcome="verified")["outcome"],
                         "manual_required")

    @override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=True)
    def test_queue_binding_and_readback(self):
        from apps.accounts.models import CustomUser
        from apps.rpa.models import RPAAgent, RPATool
        from rest_framework.test import APIRequestFactory, force_authenticate

        tenant = Tenant.objects.get(pk=self.store.tenant_id)
        self.user = CustomUser.objects.create_user(username="operator", tenant=tenant)
        worker = CustomUser.objects.create_user(username="station", tenant=tenant, user_type="rpa")
        agent = RPAAgent.objects.create(tenant=tenant, user=worker, name="station", execution_mode="production")
        RPATool.objects.create(tenant=tenant, code="lazada-flash-3", name="flash",
                               config={"agent_id": agent.pk, "shop": "local"})
        ticket = self.post(**dict(self.begin, op="preview"))["ticket"]
        queued = dict(self.begin, op="enqueue", ticket=ticket)
        self.plan.return_value["rows"][0]["price"] = "9.90"
        with self.assertRaises(ValidationError):
            self.post(**queued)
        self.plan.return_value["rows"][0]["price"] = "10.00"
        task = self.post(**queued)
        self.assertEqual(task["status"], "pending")
        with self.assertRaises(ValidationError):
            self.post(**queued)

        def post(op, shop="local", **data):
            req = APIRequestFactory().post("/", dict(data, op=op, store="PH", shop=shop), format="json")
            force_authenticate(req, user=worker)
            return bridge.LazadaWorker.as_view()(req, store_id=3)

        self.assertEqual(post("claim", shop="wrong").status_code, 403)
        bridge.RPATask.objects.filter(pk=task["id"]).update(
            created_at=bridge.timezone.now() - bridge.timedelta(minutes=6))
        task = self.post(**queued)
        self.assertEqual(bridge.RPATask.objects.filter(status="cancelled").count(), 1)
        self.assertEqual(post("claim").data["data"]["task_id"], task["id"])
        self.assertEqual(post("claim").data["data"]["status"], "empty")
        self.assertEqual(post("guard", task_id=task["id"]).data["data"], self.slot)
        self.assertEqual(post("finish", task_id=task["id"], id="9", outcome="verified").data["data"]["outcome"],
                         "verified")

    @override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=True)
    def test_begin_rechecks_complete_preview(self):
        ticket = self.post(**dict(self.begin, op="preview"))["ticket"]
        for field, value in (("sku_id", "replacement"), ("price", "11.00")):
            with self.subTest(field=field), patch.dict(self.rows[0], {field: value}):
                with self.assertRaises(ValidationError):
                    self.post(**self.begin, ticket=ticket)
        for obj in (self.user, self.store):
            with patch.object(obj, "pk", 99), self.assertRaises(ValidationError):
                self.post(**self.begin, ticket=ticket)
        with self.assertRaises(ValidationError):
            self.post(**self.begin)
        self.assertFalse(bridge.RPATask.objects.exists())


    @override_settings(FLASH_SALES_LIVE_ENABLED=False, LAZADA_FLASH_LIVE_ENABLED=False)
    def test_preview_queue_isolated_from_marketplace_writes(self):
        from apps.accounts.models import CustomUser
        from apps.rpa.models import RPAAgent, RPATool
        from rest_framework.test import APIRequestFactory, force_authenticate

        tenant = Tenant.objects.get(pk=self.store.tenant_id)
        self.user = CustomUser.objects.create_user(username="operator", tenant=tenant)
        worker = CustomUser.objects.create_user(username="station", tenant=tenant, user_type="rpa")
        agent = RPAAgent.objects.create(tenant=tenant, user=worker, name="station", execution_mode="production")
        RPATool.objects.create(tenant=tenant, code="lazada-flash-3", name="flash",
                               config={"agent_id": agent.pk, "shop": "local"})

        from apps.lazada_flash.lazada_views import add_configurations
        summary = [{"id": 3}, {"id": 4}]
        add_configurations(summary, tenant.pk)
        self.assertTrue(summary[0]["bound"])
        self.assertFalse(summary[1]["bound"])
        self.assertEqual(summary[0]["rule"]["stock"], 5)
        self.assertNotIn("shop", summary[0])

        def send(op, shop="local", **data):
            req = APIRequestFactory().post("/", dict(data, op=op, shop=shop, store="PH"), format="json")
            force_authenticate(req, user=worker)
            return bridge.LazadaWorker.as_view()(req, store_id=3)

        with self.assertRaises(ValidationError):
            self.post(**dict(self.begin, op="draft"))
        self.slot.update(action="ready", activity_ids=[])
        task = self.post(**dict(self.begin, op="draft"))
        self.assertTrue(task["preview"])
        self.assertFalse(bridge.executions(tenant.pk, 3).exists())
        with self.assertRaises(ValidationError):
            self.post(**dict(self.begin, op="draft"))
        self.assertEqual(send("claim_draft", shop="incorrect").status_code, 403)
        self.assertEqual(send("claim").status_code, 403)
        self.assertEqual(send("claim_draft").data["data"]["task_id"], task["id"])
        self.assertEqual(send("claim_draft").data["data"]["status"], "empty")
        self.assertEqual(send("finish_draft", task_id=task["id"], verified=292, differences=1).data["data"]["verified"], 0)
        self.assertEqual(send("finish_draft", task_id=task["id"], verified=292, differences=0).status_code, 404)
        second = self.post(**dict(self.begin, op="draft"))
        send("claim_draft")
        self.assertEqual(send("finish_draft", task_id=second["id"], verified=292, differences=0).data["data"]["verified"], 292)
