from types import SimpleNamespace
from unittest.mock import patch
from apps.integrations import readiness_service as readiness


def test_static_store_readiness_requires_real_active_binding():
    result = readiness._static_store_access(SimpleNamespace(platform="wildberries", regions=["RU"]))
    assert result["blocker_codes"] == ["store_authorization_missing"]
    assert result["fulfillment_modes"] == set()


def test_general_contract_does_not_implicitly_approve_regional_inventory():
    with patch.object(readiness, "get_runtime_platform_config", return_value={"contract_approved": True, "inventory_contract_approved": False}):
        for platform in ("wildberries", "ozon"):
            gate = readiness._resource_readiness(platform, ["inventory_snapshot"])["inventory_snapshot"]
            assert not gate["contract_approved"]
            assert gate["blocker_codes"] == ["inventory_contract_not_approved"]


def test_outbound_hosts_are_normalized_without_network():
    with patch.object(readiness, "get_runtime_setting", return_value=["https://API-SELLER.OZON.RU/path", "common-api.wildberries.ru."]):
        assert readiness._allowed_host_names() == {"api-seller.ozon.ru", "common-api.wildberries.ru"}
