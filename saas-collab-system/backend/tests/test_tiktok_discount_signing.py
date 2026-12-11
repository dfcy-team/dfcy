import hashlib
import hmac
import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from rest_framework.exceptions import ValidationError
from apps.discounts import provider


def install(monkeypatch, settings, secret, platform="tiktok"):
    settings.DISCOUNTS_LIVE_ENABLED = True
    settings.DISCOUNTS_WRITE_ENABLED = True
    settings.DISCOUNTS_APPROVED_PLATFORMS = (platform,)
    config = SimpleNamespace(network_enabled=True, sync_read_enabled=True, status="verified",
                             platform_config={"app_key": "FAKE_APP", "partner_id": "123"})
    auth = SimpleNamespace(integration_config=config, scopes=["seller.promotion.info", "seller.promotion.write"],
                           region="PH", shop_cipher="FAKE_CIPHER", platform_store_id="456")
    captured = []

    class Http:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0

        def request(self, method, url, **kwargs):
            captured.append((method, url, kwargs))
            return SimpleNamespace(json=lambda: {"code": 0, "data": {}, "response": {}})

    host = {"tiktok": "https://open-api.tiktokglobalshop.com", "shopee": "https://partner.shopeemobile.com", "lazada": ""}[platform]
    monkeypatch.setattr(provider, "authorization", lambda *args: auth)
    monkeypatch.setattr(provider, "require_live_mode", lambda *args: None)
    monkeypatch.setattr(provider, "get_runtime_platform_config", lambda *args: {"api_host": host})
    monkeypatch.setattr(provider, "retrieve_marketplace_credentials", lambda *args, **kwargs: (secret, "FAKE_TOKEN"))
    monkeypatch.setattr(provider, "PlatformHttpClient", Http)
    monkeypatch.setattr(provider.DiscountAdapter, "_pace", lambda *args: None)
    return provider.DiscountAdapter(SimpleNamespace(business_model="local"), platform), captured


@pytest.mark.parametrize("method,suffix,body", [
    ("GET", "/100", None),
    ("POST", "/search", {"page_size": 100, "activity_title": "假活动"}),
    ("PUT", "/100/products", {"products": [{"id": "1", "skus": [{"id": "2", "activity_price_amount": "330"}]}]}),
    ("DELETE", "/100/products", None),
])
def test_edge_whitespace_key_signs_exact_wire_bytes(monkeypatch, settings, method, suffix, body):
    adapter, sent = install(monkeypatch, settings, " \tFAKE_SECRET\r\n")
    adapter.call(provider.TK_BASE + suffix, method, body=body, write=method in {"PUT", "DELETE"})
    assert len(sent) == 1
    _, url, kwargs = sent[0]
    parsed = urlsplit(url)
    params = dict(parse_qsl(parsed.query))
    signature = params.pop("sign")
    encoded = kwargs["raw_body"] or b""
    expected_body = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode() if body is not None else b""
    assert encoded == expected_body
    base = "FAKE_SECRET" + parsed.path + "".join(k + params[k] for k in sorted(params)) + encoded.decode() + "FAKE_SECRET"
    assert signature == hmac.new(b"FAKE_SECRET", base.encode(), hashlib.sha256).hexdigest()
    assert {k.lower(): v for k, v in kwargs["headers"].items()}["content-type"] == "application/json"
    assert kwargs["headers"]["x-tts-access-token"] == "FAKE_TOKEN"
    assert kwargs["retry"] is False


@pytest.mark.parametrize("secret", [" ", "\r\n", "\t "])
def test_blank_normalized_key_never_reaches_transport(monkeypatch, settings, secret):
    adapter, sent = install(monkeypatch, settings, secret)
    with pytest.raises(ValidationError):
        adapter.call(provider.TK_BASE + "/search", "POST", body={"page_size": 100})
    assert sent == []


def test_tiktok_search_pagination_is_in_json_body():
    adapter = provider.DiscountAdapter(None, "tiktok")
    sent = []

    def call(path, method="GET", **kwargs):
        sent.append((path, method, kwargs))
        assert kwargs.get("query") is None
        assert kwargs["body"]["page_size"] == 100
        if len(sent) == 1:
            assert "page_token" not in kwargs["body"]
            return {"activities": [{"id": "1", "activity_type": "FIXED_PRICE"}], "next_page_token": "FAKE_CURSOR"}
        assert kwargs["body"]["page_token"] == "FAKE_CURSOR"
        return {"activities": [{"id": "2", "activity_type": "FIXED_PRICE"}], "total_count": 2}

    adapter.call = call
    adapter.detail = lambda key: ({"external_id": key, "kind": "FIXED_PRICE"}, [])
    assert len(list(adapter.activities())) == 2
    assert len(sent) == 2


@pytest.mark.parametrize("platform", ["shopee", "lazada"])
def test_other_platform_keys_keep_existing_behavior(monkeypatch, settings, platform):
    secret = " FAKE_OTHER_SECRET "
    adapter, sent = install(monkeypatch, settings, secret, platform)
    path = "/api/v2/discount/get_discount_list" if platform == "shopee" else "/products/get"
    adapter.call(path)
    _, url, kwargs = sent[0]
    params = dict(parse_qsl(urlsplit(url).query))
    signature = params.pop("sign")
    if platform == "shopee":
        message = f"123{path}{params['timestamp']}FAKE_TOKEN456"
        expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    else:
        message = path + "".join(k + params[k] for k in sorted(params))
        expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest().upper()
    assert signature == expected
    assert kwargs["retry"] is False
