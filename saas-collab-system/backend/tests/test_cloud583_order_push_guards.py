import hashlib
import hmac
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.test import RequestFactory

from apps.integrations import marketplace_order_push, shopee_order_push_views


rf = RequestFactory()


@pytest.mark.parametrize("callback,args", [
    (marketplace_order_push.receive, (17, "lazada")),
    (marketplace_order_push.receive, (17, "tiktok")),
    (shopee_order_push_views.receive, (17,)),
])
@pytest.mark.parametrize("method", ["get", "head"])
def test_signed_push_ingresses_reject_safe_methods(callback, args, method):
    response = callback(getattr(rf, method)("/callback/"), *args)
    assert response.status_code == 405


@pytest.mark.parametrize("callback,args", [
    (marketplace_order_push.receive, (17, "lazada")),
    (marketplace_order_push.receive, (17, "tiktok")),
    (shopee_order_push_views.receive, (17,)),
])
def test_signed_push_ingresses_hide_missing_or_disabled_configuration(callback, args):
    module = marketplace_order_push if callback is marketplace_order_push.receive else shopee_order_push_views
    with patch.object(module.PlatformIntegrationConfig.objects, "filter") as configs:
        configs.return_value.first.return_value = None
        response = callback(rf.generic("POST", "/callback/", data=b"{}", content_type="application/json"), *args)
    assert response.status_code == 404


def _marketplace_body(platform):
    if platform == "lazada":
        return json.dumps({"message_type": 0, "seller_id": "shop-1", "site": "lazada_ph",
            "timestamp": 1790000000000, "data": {"trade_order_id": "order-1",
            "trade_order_line_id": "line-1", "order_status": "shipped", "status_update_time": 1790000000}}).encode()
    return json.dumps({"type": 1, "shop_id": "shop-1", "timestamp": 1790000000,
        "data": {"order_id": "order-1", "order_status": "shipped", "update_time": 1790000000}}).encode()


@pytest.mark.parametrize("platform", ["lazada", "tiktok"])
def test_marketplace_bad_hmac_is_rejected(platform):
    options = {"order_push_enabled": True, "order_push_callback_url": "https://example.invalid/hook", "app_key": "key"}
    config = SimpleNamespace(pk=17, platform_config=options, credential_id="credential", tenant_id=4,
                             status="active", platform=platform)
    with patch.object(marketplace_order_push.PlatformIntegrationConfig.objects, "filter") as configs, \
         patch.object(marketplace_order_push, "marketplace_authorization_api_type", return_value="marketplace"), \
         patch.object(marketplace_order_push, "get_custody_backend") as custody:
        configs.return_value.first.return_value = config
        custody.return_value.retrieve_secret.return_value = "secret"
        response = marketplace_order_push.receive(rf.generic("POST", "/callback/", data=_marketplace_body(platform), content_type="application/json",
            HTTP_AUTHORIZATION="bad"), 17, platform)
    assert response.status_code == 401


def test_shopee_bad_real_hmac_is_rejected():
    options = {"order_push_enabled": True, "order_push_callback_url": "https://example.invalid/hook"}
    config = SimpleNamespace(pk=17, platform_config=options, credential_id="credential", tenant_id=4, status="active")
    with patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, "filter") as configs, \
         patch.object(shopee_order_push_views, "marketplace_authorization_api_type", return_value="marketplace"), \
         patch.object(shopee_order_push_views, "get_custody_backend") as custody:
        configs.return_value.first.return_value = config
        custody.return_value.retrieve_secret.return_value = "secret"
        response = shopee_order_push_views.receive(rf.generic("POST", "/callback/", data=b'{"bad":true}', content_type="application/json",
            HTTP_AUTHORIZATION="not-a-valid-signature"), 17)
    assert response.status_code == 401


def test_verified_replayed_shopee_event_is_idempotent_and_tenant_scoped():
    callback_url, secret = "https://example.invalid/hook", "secret"
    body = json.dumps({"code": 3, "shop_id": 42, "timestamp": 1790000001,
        "data": {"ordersn": "order-1", "status": "COMPLETED", "update_time": 1790000000}}).encode()
    signature = hmac.new(secret.encode(), callback_url.encode() + b"|" + body, hashlib.sha256).hexdigest()
    options = {"order_push_enabled": True, "order_push_callback_url": callback_url}
    config = SimpleNamespace(pk=17, platform_config=options, credential_id="credential", tenant_id=4, status="active")
    account_query = Mock()
    account_query.first.return_value = SimpleNamespace(store_id=8, expires_at=None)
    event_query = Mock()
    event_query.get_or_create.return_value = (SimpleNamespace(pk=99), False)
    with patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, "filter") as configs, \
         patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, "select_for_update") as locked_configs, \
         patch.object(shopee_order_push_views, "marketplace_authorization_api_type", return_value="marketplace"), \
         patch.object(shopee_order_push_views, "get_custody_backend") as custody, \
         patch.object(shopee_order_push_views.MarketplaceStoreAuthorization.objects, "filter", return_value=account_query) as accounts, \
         patch.object(shopee_order_push_views.WebhookEvent.objects, "get_or_create", event_query.get_or_create), \
         patch.object(shopee_order_push_views, "archive_webhook_payload") as archive, \
         patch.object(shopee_order_push_views.transaction, "atomic", return_value=nullcontext()):
        configs.return_value.first.return_value = config
        locked_configs.return_value.get.return_value = config
        custody.return_value.retrieve_secret.return_value = secret
        response = shopee_order_push_views.receive(rf.generic("POST", "/callback/", data=body, content_type="application/json",
            HTTP_AUTHORIZATION=signature), 17)
    assert response.status_code == 204
    accounts.assert_called_once_with(tenant_id=4, integration_config=config, platform="shopee",
        platform_store_id="42", status="active")
    event_query.get_or_create.assert_called_once()
    assert event_query.get_or_create.call_args.kwargs["tenant_id"] == 4
    assert archive.call_count == 0


def test_signed_but_unbound_shopee_shop_is_forbidden():
    callback_url, secret = "https://example.invalid/hook", "secret"
    body = json.dumps({"code": 3, "shop_id": 42, "timestamp": 1790000001,
        "data": {"ordersn": "order-1", "status": "COMPLETED", "update_time": 1790000000}}).encode()
    signature = hmac.new(secret.encode(), callback_url.encode() + b"|" + body, hashlib.sha256).hexdigest()
    config = SimpleNamespace(pk=17, platform_config={"order_push_enabled": True,
        "order_push_callback_url": callback_url}, credential_id="credential", tenant_id=4, status="active")
    query = Mock(); query.first.return_value = None
    with patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, "filter") as configs, \
         patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, "select_for_update") as locked_configs, \
         patch.object(shopee_order_push_views, "marketplace_authorization_api_type", return_value="marketplace"), \
         patch.object(shopee_order_push_views, "get_custody_backend") as custody, \
         patch.object(shopee_order_push_views.MarketplaceStoreAuthorization.objects, "filter", return_value=query) as accounts, \
         patch.object(shopee_order_push_views.transaction, "atomic", return_value=nullcontext()):
        configs.return_value.first.return_value = config
        locked_configs.return_value.get.return_value = config
        custody.return_value.retrieve_secret.return_value = secret
        response = shopee_order_push_views.receive(rf.generic("POST", "/callback/", data=body, content_type="application/json",
            HTTP_AUTHORIZATION=signature), 17)
    assert response.status_code == 403
    accounts.assert_called_once_with(tenant_id=4, integration_config=config, platform="shopee",
        platform_store_id="42", status="active")
