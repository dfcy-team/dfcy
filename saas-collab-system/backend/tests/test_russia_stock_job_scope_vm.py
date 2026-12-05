from unittest.mock import patch
from rest_framework import serializers
from apps.integrations.serializers import SyncJobSerializer


def test_static_stock_create_preserves_validated_view_scope_without_model_extra_fields():
    serializer = SyncJobSerializer()
    data = {"resource_type": "inventory_snapshot", "warehouse_id": 12, "wb_token_profile": "personal",
            "sync_scope": {"execution_mode": "live_readonly", "warehouse_id": 12, "wb_token_profile": "personal"}}
    with patch.object(serializers.ModelSerializer, "create", side_effect=lambda values: values):
        result = serializer.create(data)
    assert "warehouse_id" not in result and "wb_token_profile" not in result
    assert result["sync_scope"] == {"execution_mode": "live_readonly", "warehouse_id": 12, "wb_token_profile": "personal"}


def test_static_stock_input_fields_are_write_only_and_enabled_defaults_false():
    fields = SyncJobSerializer().fields
    assert fields["warehouse_id"].write_only
    assert fields["warehouse_id"].min_value == 1
    assert fields["wb_token_profile"].write_only
    assert fields["is_enabled"].default is False
