from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
import pytest
from rest_framework.exceptions import PermissionDenied
from apps.sales_management import inventory_dashboard_access as access


def actor():
    return SimpleNamespace(pk=4, tenant_id=2, is_active=True, is_superuser=False,
        updated_at=datetime(2026, 12, 5, tzinfo=timezone.utc))


def test_menu_only_identity_and_current_grants_bind_cache_fingerprint():
    user = actor()
    model = MagicMock()
    model.objects.filter.return_value.first.return_value = user
    stores = MagicMock()
    stores.order_by.return_value.values.return_value = [{"pk": 7, "code": "PH", "country_code": "PH", "platform_id": 1}]
    grant = {"scope_type": "custom", "role_id": 3, "config": {"warehouse_ids": [10], "regions": ["PH"]}}
    with patch.object(access, "get_user_model", return_value=model), patch.object(access, "get_user_permission_codes", return_value={access.MENU}), patch.object(access, "get_permission_data_scopes", return_value=[grant]) as scopes, patch("apps.sales_management.scopes._stores_for_config", return_value=stores), patch.object(access, "check_user_permission", return_value=False):
        current, first = access.resolve_inventory_access(user)
        assert current is user
        grant["config"]["warehouse_ids"] = [11]
        _, second = access.resolve_inventory_access(user)
        assert first != second
        assert any(call.args[1] == "sales_management.view" and call.kwargs.get("resource_code") == "commerce.inventory" for call in scopes.call_args_list)
        stores.order_by.return_value.values.return_value[0]["code"] = "PH-RENAMED"
        _, third = access.resolve_inventory_access(user)
        assert third != second


def test_revoked_menu_or_inactive_current_identity_is_denied():
    user = actor()
    model = MagicMock()
    with patch.object(access, "get_user_model", return_value=model), patch.object(access, "get_user_permission_codes", return_value=set()):
        model.objects.filter.return_value.first.return_value = user
        with pytest.raises(PermissionDenied): access.resolve_inventory_access(user)
        model.objects.filter.return_value.first.return_value = None
        with pytest.raises(PermissionDenied): access.resolve_inventory_access(user)
