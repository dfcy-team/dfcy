from unittest.mock import patch
import pytest
from django.core.exceptions import ValidationError
from django.test import override_settings

@override_settings(INVENTORY_REMINDERS_ENABLED=False)
def test_disabled_dispatch_does_not_query_or_prepare():
    from apps.inventory_notifications.tasks import dispatch
    with patch("apps.inventory_notifications.tasks.Reminder") as reminders, patch("apps.inventory_notifications.tasks.prepare") as prepare:
        assert dispatch() == {"status": "disabled"}
        reminders.objects.filter.assert_not_called()
        prepare.assert_not_called()

@override_settings(INVENTORY_REMINDERS_ENABLED=False)
def test_disabled_direct_feishu_delivery_does_not_resolve_credentials():
    from apps.inventory_notifications.feishu_adapter import send_delivery
    with patch("apps.inventory_notifications.feishu_adapter.resolve_target") as resolve:
        with pytest.raises(ValidationError, match="尚未启用"):
            send_delivery(None, "title", "/inventory/reminder-reports/test")
        resolve.assert_not_called()
