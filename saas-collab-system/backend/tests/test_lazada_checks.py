from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import importlib.util

from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.accounts.models import CustomUser
from apps.lazada_flash import lazada_checks as checks
from apps.rpa import views
from apps.rpa.models import RPAAgent, RPATask
from apps.tenants.models import Tenant


spec = importlib.util.spec_from_file_location("flash_agent", Path(__file__).resolve().parents[2] /
                                             "rpa-agent/agents/lazada_flash_check.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class CheckFlow(TestCase):
    def setUp(self):
        tenant = Tenant.objects.create(code="test-lz-check", name="Example")
        self.user = CustomUser.objects.create_user(username="example-agent", tenant=tenant,
                                                  user_type=CustomUser.UserType.RPA)
        self.device = RPAAgent.objects.create(user=self.user, tenant=tenant, name="check")
        self.store = SimpleNamespace(pk=3, tenant_id=tenant.pk, code="EXAMPLE")
        self.request = SimpleNamespace(user=self.user, data={"activity_id": "123456789"})
        self.expected = {"activity_id": "123456789", "sku_count": 292, "status": "SUSPEND"}

    def enqueue(self):
        with patch.object(checks, "lazada_store", return_value=self.store), patch.object(checks, "visible_stores"), \
                patch.object(checks, "get_object_or_404"), patch.object(checks, "audit"), \
                patch.object(checks, "authorization", return_value=SimpleNamespace(region="PH", integration_config=None)), \
                patch.object(checks, "LazadaReadonlyClient") as client:
            client.return_value._request.return_value = {"success": True, "data": {
                "id": "123456789", "sku_model_list": [{}] * 292, "status": "SUSPEND"}}
            return checks.LazadaChecks().post(self.request, 3).data["data"]["id"]

    def post(self, path, data):
        req = APIRequestFactory().post("/api/rpa/tasks/" + path, data, format="json")
        force_authenticate(req, user=self.user)
        if path == "claim/":
            response = views.claim_task(req)
        else:
            key, action, _ = path.split("/")
            response = {"heartbeat": views.task_heartbeat, "complete": views.complete_task,
                        "fail": views.fail_task}[action](req, task_id=int(key))
        self.assertEqual(response.status_code, 200)
        return response.data["data"]

    def test_report_and_duplicate(self):
        key = self.enqueue()
        self.assertEqual(key, self.enqueue())
        self.assertEqual(self.post("claim/", {})["status"], "empty")
        self.assertEqual(agent.run_one(self.post, "OTHER", "other", Mock()), "empty")
        self.assertEqual(agent.run_one(self.post, "EXAMPLE", "store", lambda *_: self.expected), "reported")
        task = RPATask.objects.get(pk=key)
        self.assertTrue(checks.summary(task)["matched"])
        self.assertEqual(task.attempts.count(), 1)
        self.assertEqual(agent.run_one(self.post, "EXAMPLE", "store", Mock()), "empty")

    def test_mismatch(self):
        key = self.enqueue()
        agent.run_one(self.post, "EXAMPLE", "store", lambda *_: dict(self.expected, sku_count=1))
        self.assertFalse(checks.summary(RPATask.objects.get(pk=key))["matched"])

    def test_failed_check(self):
        key = self.enqueue()
        self.assertEqual(agent.run_one(self.post, "EXAMPLE", "store", Mock(side_effect=ValueError)), "failed")
        self.assertEqual(RPATask.objects.get(pk=key).status, "failed")
