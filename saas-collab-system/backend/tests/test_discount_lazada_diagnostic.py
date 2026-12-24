import json
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
from apps.discounts import provider, services
from apps.discounts.models import Batch
from apps.integrations.net_guard import HttpResponse
from tests.test_discounts import shop

FAKE = "NOT_A_REAL_SECRET_969"


@pytest.fixture
def call_lz(settings, monkeypatch):
    settings.DISCOUNTS_APPROVED_PLATFORMS = ["lazada"]
    settings.DISCOUNTS_LIVE_ENABLED = settings.DISCOUNTS_WRITE_ENABLED = True
    config = SimpleNamespace(network_enabled=True, status="verified", sync_read_enabled=True,
                             platform_config={"app_key": "FAKE_APP"})
    auth = SimpleNamespace(region="PH", integration_config=config)
    monkeypatch.setattr(provider, "authorization", lambda *a: auth)
    monkeypatch.setattr(provider, "get_runtime_platform_config", lambda *a: {})
    monkeypatch.setattr(provider, "retrieve_marketplace_credentials", lambda *a, **kw: (FAKE, FAKE))
    monkeypatch.setattr(provider, "require_live_mode", lambda *a: None)
    monkeypatch.setattr("apps.integrations.net_guard.assert_host_allowed", lambda *a: None)
    adapter = provider.DiscountAdapter(SimpleNamespace(business_model="local"), "lazada")
    adapter._pace = Mock()
    wire = Mock()
    monkeypatch.setattr(provider, "gateway_transport", wire)

    def call(status, body, write=True):
        wire.reset_mock()
        wire.return_value = HttpResponse(status, {}, json.dumps(body))
        wire.side_effect = TimeoutError(FAKE) if status is None else None
        try:
            if write:
                return adapter.call("/product/price_quantity/update", "POST", body={}, write=True)
            return adapter.call("/product/item/get")
        finally:
            assert wire.call_count == 1
    return call


@pytest.mark.parametrize("http,code,write,uncertain,reason", [
    (200, "ApiCallLimit", False, False, "限流"),
    (200, "InvalidParameter", True, False, "参数"),
    (200, 500, True, False, "code=500"),
    (400, "MissingParameter", True, True, "MissingParameter"),
    (429, "ApiCallLimit", True, True, "限流"),
    (503, FAKE, True, True, "未识别平台错误码"),
    (200, FAKE, True, False, "未识别平台错误码"),
])
def test_error_contract(call_lz, http, code, write, uncertain, reason):
    with pytest.raises(provider.PlatformFailure) as result:
        call_lz(http, {"code":code, "request_id":FAKE, "message":"https://invalid.test/?sign="+FAKE}, write)
    msg = str(result.value)
    assert reason in msg and f"HTTP {http}" in msg and "req-" not in msg
    assert "https" not in msg and FAKE not in msg and len(msg) <= 200
    assert result.value.uncertain == uncertain


def test_detail_redaction(call_lz):
    with pytest.raises(provider.PlatformFailure) as result:
        call_lz(200, {"code":"500", "detail":[{"message":FAKE, "code":"BIZ_CHECK_NO_EDIT_ITEM_LOCK",
                                              "field":"SKU_PRICE"}, {"code":FAKE}]})
    assert "BIZ_CHECK_NO_EDIT_ITEM_LOCK" in str(result.value)
    assert "SKU_PRICE" in str(result.value) and FAKE not in str(result.value)


@pytest.mark.parametrize("status,payload", [(None,{}), (200, []), (200, {"code":"0"})])
def test_no_unsafe_retry(call_lz, status, payload):
    with pytest.raises(provider.PlatformFailure) as result:
        call_lz(status, payload)
    assert result.value.uncertain and FAKE not in str(result.value)


def test_success(call_lz):
    assert call_lz(200, {"code":"0","data":{"ok":1}})=={"ok":1}


@pytest.mark.django_db
@pytest.mark.parametrize("phase", ["before","reject","after","timeout"])
def test_stored_message_and_unsent_tail(shop, phase):
    user, store, _ = shop
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform="lazada",
                                 request_id=uuid.uuid4(), source="quick")
    items = []
    for i in range(21):
        item = dict(product_id="1", sku_id=str(i), seller_sku="A"+str(i), original_price="100",price="20")
        items.append(item)
        batch.attempts.create(store=store, target=dict(item, external_id="1",op="price", auth_id=1,
                                                      before=item,after=dict(item,price="21")))
    error = provider.PlatformFailure("Lazada code=ApiCallLimit", uncertain=phase=="timeout")
    meta = {"kind":"FIXED_PRICE"}
    with patch.object(services,"require_stores"), patch("apps.discounts.direct.check_store"), \
         patch.object(services,"DiscountAdapter") as factory:
        api = factory.return_value
        api.platform = "lazada"
        api.detail.side_effect = [error] if phase=="before" else [(meta,items),error]
        if phase in ("reject","timeout"):
            api.write_prices.side_effect = error
        services._run_batch(batch.pk)
    rows = list(batch.attempts.order_by("pk"))
    assert api.write_prices.call_count == (0 if phase=="before" else 1)
    assert all("code=ApiCallLimit" in a.message for a in rows[:20])
    assert all(a.status==("uncertain" if phase in ("after","timeout") else "failed") for a in rows[:20])
    if phase=="before":
        assert all("写前" in a.message and "未提交" in a.message for a in rows)
    else:
        assert "未提交" in rows[-1].message and "ApiCallLimit" not in rows[-1].message
    if phase=="after":
        assert "回读" in rows[0].message and "待核对" in rows[0].message

@pytest.mark.parametrize("message,expected", [
    ("SKU_PRICE is locked by campaign", "平台提示价格锁定"),
    ("SKU_PRICE format invalid", "SKU_PRICE"),
    ("price field is not locked", "code=500"),
])
def test_safe_hints_only(call_lz, message, expected):
    with pytest.raises(provider.PlatformFailure) as result:
        call_lz(200, {"code":"500", "data":{"detail":[{"message":message + " " + FAKE}]}})
    text = str(result.value)
    assert expected in text and FAKE not in text
    if expected != "平台提示价格锁定":
        assert "平台提示价格锁定" not in text
