from copy import deepcopy
from apps.integrations.production_settings_api import _preserve_omitted_runtime_fields


def test_partial_runtime_edit_keeps_other_platform_and_network_approvals():
    current = {"network": {"enabled": True, "security_approved": True},
        "platforms": {"wildberries": {"contract_approved": True, "inventory_contract_approved": True},
                      "tiktok": {"auto_refresh_bindings": [1], "auto_refresh_exclusions": [2]}}}
    before = deepcopy(current)
    merged = _preserve_omitted_runtime_fields({"platforms": {"tiktok": {"contract_approved": False}}}, current)
    assert merged["platforms"]["wildberries"] == current["platforms"]["wildberries"]
    assert merged["network"] == current["network"]
    assert merged["platforms"]["tiktok"]["auto_refresh_bindings"] == [1]
    assert current == before


def test_explicit_false_and_empty_list_survive_and_sidecar_fields_not_inherited():
    merged = _preserve_omitted_runtime_fields({"network": {"enabled": False}, "platforms": {"tiktok": {"auto_refresh_bindings": []}}},
        {"network": {"enabled": True}, "modules": {"release": "independent"},
         "platforms": {"tiktok": {"auto_refresh_bindings": [1]}, "hualei_wms": {"contract_approved": False}}})
    assert merged["network"]["enabled"] is False
    assert merged["platforms"]["tiktok"]["auto_refresh_bindings"] == []
    assert "modules" not in merged
    assert "hualei_wms" not in merged["platforms"]
