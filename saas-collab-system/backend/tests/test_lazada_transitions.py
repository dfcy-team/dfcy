from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace
from datetime import datetime

from rest_framework.exceptions import ValidationError
from apps.lazada_flash import transitions as api


class TransitionTests(TestCase):
    def setUp(self):
        self.item = dict(id="90022", status="SUSPEND", period_start_time="2030-01-01 06:00:00",
                         period_end_time="2030-01-01 12:00:00",
                         sku_model_list=[dict(item_id="2", sku_id="3", price="95", sku_quantity="5")])
        self.client = Mock()
        self.client._request.return_value = dict(success=True, data=self.item)
        self.store = SimpleNamespace(timezone="Asia/Manila", pk=3, code="LZ9PH")

    def test_activation_requires_exact_price_stock_and_identity(self):
        row = dict(item_id="2", sku_id="3", price="95.00", quantity=5, reason="")
        with patch.object(api, "rule_for"), patch.object(api, "preview", return_value=dict(rows=[row])):
            self.assertEqual(api.review(self.client, self.store, "90022", "activate")["count"], 1)
            for field, value in (("price","94.99"), ("quantity",4), ("sku_id","4"), ("reason","库存不足")):
                with patch.dict(row, {field:value}), self.assertRaises(ValidationError):
                    api.review(self.client, self.store, "90022", "activate")

    def test_finished_or_changed_cannot_pause(self):
        for status in ("FINISH", "SUSPEND"):
            self.item["status"] = status
            with self.assertRaises(ValidationError):
                api.review(self.client, self.store, "90022", "deactivate")

    def test_readback_requires_matching_list_and_detail(self):
        self.item["status"] = "NOT_START"
        plan = api.review(self.client, self.store, "90022", "deactivate")
        self.item["status"] = "SUSPEND"
        match = (datetime(2030,1,1,6), datetime(2030,1,1,12), "SUSPEND", "90022")
        for states, ok in (([],False), ([match,match],False), ([match],True)):
            with patch.object(api, "scheduled_activities", return_value=states):
                self.assertEqual(api.verified(self.client, plan), ok)

    def test_pause_precedes_free_slot(self):
        from apps.lazada_flash.lazada_views import nearest_slots
        now = datetime(2030,1,1,10)
        slots = nearest_slots(now,[12,18],[(now.replace(hour=12),now.replace(hour=18),"SUSPEND","90022")])
        self.assertEqual(slots[0]["activity_ids"], ["90022"])
        self.assertEqual(slots[0]["action"], "review")
        self.assertTrue(slots[0]["recommended"])
        self.assertFalse(slots[1].get("recommended"))

    def test_no_provider_retry(self):
        self.client.authorization.region = "PH"
        self.client.platform_config = {"app_key":"example"}
        self.client.custody.retrieve_secret.return_value = "example"
        self.client.custody.retrieve_access_token.return_value = "example"
        self.client.http.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            api.send_once(self.client,dict(id="90022",action="deactivate"))
        self.client.http.request.assert_called_once()
        args, kw = self.client.http.request.call_args
        self.assertEqual(args, ("POST","https://api.lazada.com.ph/rest/promotion/storeflashsale/deactivate"))
        self.assertFalse(kw["retry"])
        self.assertEqual(kw["form_body"]["id"],"90022")

    def setup_endpoint(self):
        from contextlib import nullcontext
        from django.test import override_settings
        self.enterContext(override_settings(FLASH_SALES_LIVE_ENABLED=True, LAZADA_FLASH_LIVE_ENABLED=True))
        for name in ("authorized_stores", "visible_stores", "get_object_or_404", "authorization",
                     "LazadaReadonlyClient", "last_change", "audit"):
            setattr(self, name, self.enterContext(patch.object(api, name)))
        self.enterContext(patch.object(api.transaction, "atomic", side_effect=nullcontext))
        self.enterContext(patch("apps.lazada_flash.lazada_execution.drafts")).return_value.filter.return_value.exists.return_value = False
        self.enterContext(patch("apps.lazada_flash.models.LazadaFlashStoreTask.objects.filter")).return_value.exists.return_value = False
        self.tasks = self.enterContext(patch("apps.lazada_flash.lazada_execution.executions"))
        self.tasks.return_value.filter.return_value.exists.return_value = False
        self.store.tenant_id = 7
        self.get_object_or_404.return_value = self.store
        self.authorization.return_value = SimpleNamespace(pk=18, region="PH", integration_config=None)
        self.LazadaReadonlyClient.return_value = self.client
        self.version = self.enterContext(patch.object(api, "activity_version", return_value=0))
        self.last_change.return_value = None
        self.item["status"] = "NOT_START"
        self.view = api.ActivityTransition()
        self.request = SimpleNamespace(user=SimpleNamespace(pk=11,tenant_id=7),
                                       data=dict(op="review",action="deactivate",id="90022",batch=False))
        self.send = self.enterContext(patch.object(api, "send_once", return_value=False))

    def test_approval_is_tied_to_operator_and_activity(self):
        self.setup_endpoint()
        ticket = self.view.post(self.request, 3).data["data"]["ticket"]
        self.request.data.update(op="apply", ticket=ticket)
        self.request.user.pk = 10
        with self.assertRaises(ValidationError):
            self.view.post(self.request, 3)
        self.request.user.pk = 11
        self.item["sku_model_list"][0]["price"] = "93"
        with self.assertRaises(ValidationError):
            self.view.post(self.request, 3)
        self.send.assert_not_called()

    def test_disabled_gate_and_outstanding_task(self):
        from django.test import override_settings
        self.setup_endpoint()
        ticket = self.view.post(self.request, 3).data["data"]["ticket"]
        self.request.data.update(op="apply", ticket=ticket)
        with override_settings(LAZADA_FLASH_LIVE_ENABLED=False), self.assertRaises(api.PermissionDenied):
            self.view.post(self.request, 3)
        self.tasks.return_value.filter.return_value.exists.return_value = True
        with self.assertRaises(ValidationError):
            self.view.post(self.request, 3)
        self.send.assert_not_called()

    def test_timeout_rechecks_without_resubmitting(self):
        self.setup_endpoint()
        ticket = self.view.post(self.request, 3).data["data"]["ticket"]
        self.request.data.update(op="apply", ticket=ticket)
        intent = SimpleNamespace(action="lz_state_intent", pk=87, after_data={"id":"90022"})
        self.last_change.side_effect = [None,None,intent,intent,intent]
        self.send.side_effect = TimeoutError
        with patch.object(api, "verified", return_value=False):
            for op in ("apply","apply","verify"):
                self.request.data["op"] = op
                self.assertEqual(self.view.post(self.request, 3).status_code,409)
        self.send.assert_called_once()

    def test_other_activity_receipt_does_not_invalidate_approval_but_same_id_does(self):
        self.setup_endpoint()
        self.request.data["batch"] = True
        ticket = self.view.post(self.request, 3).data["data"]["ticket"]
        self.request.data.update(op="apply", ticket=ticket)
        self.last_change.return_value = SimpleNamespace(action="lz_state_verified",pk=23,after_data={"id":"90023"})
        with patch.object(api.ActivityTransition, "confirm", return_value=True):
            self.assertTrue(self.view.post(self.request,3))
        self.version.assert_called_with(self.store,"90022")
        self.version.return_value = 24
        with self.assertRaises(ValidationError):
            self.view.post(self.request,3)
        self.send.assert_called_once()

    def test_official_activate_form_uses_original_id(self):
        self.client.authorization.region = "PH"
        self.client.platform_config = {"app_key":"example"}
        self.client.custody.retrieve_secret.return_value = "example"
        self.client.custody.retrieve_access_token.return_value = "example"
        self.client.http.request.return_value.json.return_value = {"success":"true"}
        self.assertFalse(api.send_once(self.client,dict(id="90022",action="activate")))
        args, kw = self.client.http.request.call_args
        self.assertEqual(args, ("POST","https://api.lazada.com.ph/rest/promotion/storeflashsale/activate"))
        self.assertFalse(kw["retry"])
        self.assertEqual(kw["form_body"]["id"],"90022")
