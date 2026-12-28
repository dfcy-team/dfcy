from types import SimpleNamespace
from unittest.mock import patch
from unittest import TestCase

from django.http import Http404
from rest_framework.exceptions import ValidationError

from apps.lazada_flash import lazada_views as api


class LazadaWorkspaceTests(TestCase):
    def setUp(self):
        self.request = SimpleNamespace(user=SimpleNamespace(tenant_id=7), query_params={"store_id": "3"})
        self.view = api.LazadaWorkspace()
        self.stores = self.mock("visible_stores")
        self.store = self.mock("get_object_or_404")
        self.auth = self.mock("MarketplaceStoreAuthorization")
        self.auth.objects.filter.return_value.select_related.return_value = [SimpleNamespace(integration_config=object())]
        self.client = self.mock("LazadaReadonlyClient")

    def mock(self, name):
        obj = patch.object(api, name)
        self.addCleanup(obj.stop)
        return obj.start()

    def test_visible_stores_only(self):
        self.request.query_params = {}
        self.view.get(self.request)
        self.stores.assert_called_once_with(self.request.user)
        self.stores.return_value.filter.assert_called_once_with(platform__platform_type="lazada", status="active")
        self.client.assert_not_called()

    def test_foreign_store(self):
        self.store.side_effect = Http404
        with self.assertRaises(Http404):
            self.view.get(self.request)
        self.store.assert_called_once_with(self.stores.return_value.filter.return_value, pk=3)
        self.client.assert_not_called()

    def test_activity(self):
        call = self.client.return_value._request
        call.return_value = {"success": True, "data": {"total": 1, "data_list": [{
            "id": 123, "period_start_time": "2026-12-24 12:00:00", "period_end_time": "2026-12-24 18:00:00",
            "sku_model_list": [{}] * 292, "status": "SUSPEND"}]}}
        item = self.view.get(self.request).data["data"]["rows"][0]
        self.assertEqual((item["id"], item["sku_count"], item["status"]), ("123", 292, "SUSPEND"))
        self.auth.objects.filter.assert_called_once_with(tenant_id=7, store=self.store.return_value,
                                                        platform="lazada", status="active")
        call.assert_called_once_with("/rest/promotion/storeflashsale/list", {"cur_page": "1", "page_size": "10"})

    def test_missing_history_skus_do_not_hide_activities(self):
        event = dict(id=123, period_start_time="2024-10-30 18:00:00",
                     period_end_time="2024-10-31 00:00:00", status="FINISH")
        self.client.return_value._request.return_value = {
            "success": True, "data": {"total": 2, "data_list": [event, dict(event, id=124, sku_model_list=[{}])]}}
        response = self.view.get(self.request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["sku_count"] for row in response.data["data"]["rows"]], [None, 1])

    def test_invalid_page(self):
        self.request.query_params["page"] = "0"
        with self.assertRaises(ValidationError):
            self.view.get(self.request)
        self.client.assert_not_called()

    def test_provider_error(self):
        self.client.return_value._request.side_effect = ValidationError("internal diagnostic")
        response = self.view.get(self.request)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("internal diagnostic", str(response.data))

    def test_status_and_id_are_filtered_by_provider(self):
        call = self.client.return_value._request
        self.request.query_params.update(status="FINISH", page="2")
        call.return_value = {"success": True, "data": {"total": 0, "data_list": []}}
        self.view.get(self.request)
        call.assert_called_once_with("/rest/promotion/storeflashsale/list",
                                     {"cur_page": "2", "page_size": "10", "status": "FINISH"})
        self.request.query_params.update(activity_id="456")
        call.return_value = {"success": True, "data": {"id": 456, "status": "SUSPEND"}}
        self.assertEqual(self.view.get(self.request).data["data"]["total"], 0)
        call.assert_called_with("/rest/promotion/storeflashsale/get", {"id": "456"})
        self.request.query_params.update(status="other")
        with self.assertRaises(ValidationError):
            self.view.get(self.request)
