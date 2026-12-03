import hashlib
import json
from types import SimpleNamespace

import pytest
from django.test import override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.hualei_wms import API_URL, HualeiWmsClient


def test_sign_vector_and_empty_body():
    text = "2026-12-03 10:20:30&searchInventory&S7732&secret"
    assert HualeiWmsClient.sign("2026-12-03 10:20:30", "searchInventory", "S7732", "secret") == hashlib.md5(text.encode()).hexdigest().upper()
    assert HualeiWmsClient.sign("t", "getWarehouse", "S7732", "k", "") == hashlib.md5(b"t&getWarehouse&S7732&k").hexdigest().upper()
    # Independently calculated from the documented ampersand sequence.
    assert HualeiWmsClient.sign("2024-03-14 17:10:57", "searchProduct", "JTT",
        "8B58F6E267C651E1A59B661D2471E528", '{"sku":"JTT-FOOD-GUOLAN"}') == "7D8DB26B36E33E218612E4D233242B50"


def client(response_data=None, *, status=200):
    cfg = SimpleNamespace(platform_config={"api_host": API_URL, "partner_code": "S7732", "site_code": "RU"},
        connect_timeout_seconds=2, read_timeout_seconds=3, credential_id="opaque")
    auth = SimpleNamespace(external_warehouse_code="WH-1")
    custody = SimpleNamespace(retrieve_secret=lambda _ref: "secret")
    class Http:
        calls = []
        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return SimpleNamespace(status_code=status, text=json.dumps({"code": 200, "data": response_data or []}))
    http = Http()
    return HualeiWmsClient(cfg, auth, http, custody), http


def test_reject_cross_warehouse_and_duplicate_sku(monkeypatch):
    c, _ = client([{"sku": "A", "warehouseCode": "WH-2", "onloadQty": 0, "onShelfQty": 0, "frozenQty": 0, "availableQty": 0, "checkFrozenQty": 0}])
    monkeypatch.setattr(c, "preflight", lambda: None)
    with pytest.raises(ValidationError):
        c.fetch_inventory()
    c, _ = client([{"sku": "A", "warehouseCode": "WH-1", "onloadQty": 0, "onShelfQty": 0, "frozenQty": 0, "availableQty": 0, "checkFrozenQty": 0}] * 2)
    monkeypatch.setattr(c, "preflight", lambda: None)
    with pytest.raises(ValidationError):
        c.fetch_inventory()


def test_only_read_methods_and_redirect_is_not_followed(monkeypatch):
    c, http = client()
    with pytest.raises(PermissionDenied):
        c._request("createOrder")
    monkeypatch.setattr(c, "preflight", lambda: None)
    http.request = lambda *args, **kwargs: SimpleNamespace(status_code=302, text="")
    with pytest.raises(ValidationError):
        c.discover_warehouses()


@override_settings(HUALEI_WMS_ALLOW_HTTP=False, LIVE_PLATFORM_ALLOWED_HOSTS=["wms.xxl-express.net"])
def test_http_requires_explicit_setting_and_allowlisted_host():
    from apps.integrations.hualei_wms import _HualeiTransport
    with pytest.raises(PermissionDenied):
        _HualeiTransport().request("POST", API_URL, form_body={}, connect_timeout=1, read_timeout=1, retry=False)


@override_settings(HUALEI_WMS_ALLOW_HTTP=True, LIVE_PLATFORM_ALLOWED_HOSTS=[])
def test_http_still_requires_net_guard_allowlist(monkeypatch):
    from apps.integrations import hualei_wms
    monkeypatch.setattr(hualei_wms, "get_allowed_hosts", lambda: set())
    with pytest.raises(PermissionDenied):
        hualei_wms._HualeiTransport().request("POST", API_URL, form_body={}, connect_timeout=1, read_timeout=1, retry=False)


def test_unrequested_sku_and_invalid_quantities_rejected(monkeypatch):
    row = {"sku": "OTHER", "warehouseCode": "WH-1", "onloadQty": 0, "onShelfQty": 0,
           "frozenQty": 0, "availableQty": 0}
    c, _ = client([row])
    monkeypatch.setattr(c, "preflight", lambda: None)
    with pytest.raises(ValidationError):
        c.fetch_inventory(["ASKED"])
    row["sku"] = "ASKED"
    row["onloadQty"] = 1.5
    with pytest.raises(ValidationError):
        c.fetch_inventory(["ASKED"])


def test_bad_warehouse_rejected_even_verification_only(monkeypatch):
    c, _ = client([])
    c.authorization.external_warehouse_code = "仓库,2"
    c.verification_only = True
    monkeypatch.setattr(c, "preflight", lambda: None)
    with pytest.raises(PermissionDenied):
        c.fetch_inventory()


@override_settings(HUALEI_WMS_ENABLED=True, DEBUG=False)
def test_preflight_requires_runtime_contract_and_network_approvals(monkeypatch):
    from apps.integrations import hualei_production_settings
    monkeypatch.setattr(hualei_production_settings, "get_contract_override", lambda: None)
    from apps.integrations import capability, hualei_wms, production_settings
    from apps.common import module_gate
    c, _ = client()
    monkeypatch.setattr(capability, "live_network_mode_enabled", lambda: True)
    monkeypatch.setattr(capability, "live_platform_security_approved", lambda: True)
    monkeypatch.setattr(capability, "approved_custody_configured", lambda: True)
    monkeypatch.setattr(module_gate, "is_module_enabled", lambda _name: True)
    monkeypatch.setattr(production_settings, "get_runtime_platform_config", lambda _name: {"contract_approved": False})
    with pytest.raises(PermissionDenied):
        c.preflight()
    monkeypatch.setattr(production_settings, "get_runtime_platform_config", lambda _name: {"contract_approved": True})
    monkeypatch.setattr(production_settings, "get_runtime_setting", lambda *_a, **_kw: False)
    monkeypatch.setattr(hualei_wms, "get_allowed_hosts", lambda: {"wms.xxl-express.net"})
    with pytest.raises(PermissionDenied):
        c.preflight()


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_explicit_runtime_contract_revocation_overrides_hotfix_fallback(monkeypatch):
    from apps.integrations import hualei_production_settings
    monkeypatch.setattr(hualei_production_settings, "get_contract_override", lambda: None)
    from apps.integrations import hualei_wms, production_settings
    version = SimpleNamespace(value={"platforms": {"hualei_wms": {"contract_approved": False}}})
    monkeypatch.setattr(production_settings, "get_effective_runtime_version", lambda: version)
    monkeypatch.setattr(production_settings, "get_runtime_platform_config", lambda _: {"contract_approved": False})
    assert hualei_wms.contract_approved() is False
    monkeypatch.setattr(production_settings, "get_effective_runtime_version", lambda: SimpleNamespace(value={"platforms": {}}))
    assert hualei_wms.contract_approved() is True
