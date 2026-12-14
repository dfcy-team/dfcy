from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from apps.integrations.oauth_errors import OAUTH_PROVIDER_ERROR, OAUTH_RATE_LIMITED, OAuthFlowError
from apps.integrations.readonly_clients import TikTokReadonlyClient


@pytest.mark.parametrize("code", [OAUTH_RATE_LIMITED, OAUTH_PROVIDER_ERROR])
def test_creator_search_first_page_and_shared_backoff(code):
    request = Mock(return_value={"data": {"creators": [{"username": "sample"}]}})
    client = SimpleNamespace(http=SimpleNamespace(max_retries=3), _request=request,
                             authorization=SimpleNamespace(shop_cipher="shop-one", scopes=["creator.read"]))
    search = TikTokReadonlyClient.search_marketplace_creator_handle
    broker = Mock()
    broker.eval.side_effect = [(0, 0), (0, 0), 1, (1, 280000)]
    runtime = {"affiliate_seller_creator_read_approved": True, "affiliate_seller_creator_scope": "creator.read"}
    with patch("redis.Redis.from_url", return_value=broker), patch(
        "apps.integrations.readonly_clients.get_runtime_platform_config", return_value=runtime
    ):
        assert search(client, "sample") == [{"username": "sample"}]
        request.assert_called_once_with("/affiliate_seller/202508/marketplace_creators/search", method="POST",
                                        query={"shop_cipher": "shop-one", "page_size": 12},
                                        body={"keyword": "sample"}, creator_diagnostics=True)
        assert client.http.max_retries == 0
        rejected = OAuthFlowError(code)
        rejected.platform_error_code = "36009002"
        request.side_effect = rejected
        with pytest.raises(OAuthFlowError) as limited:
            search(client, "sample")
        assert limited.value.controlled_code == OAUTH_RATE_LIMITED
        assert limited.value.retry_after == 300
        assert broker.eval.call_count == 3
        client.authorization.shop_cipher = "shop-two"
        with pytest.raises(OAuthFlowError) as caught:
            search(client, "another")
        assert caught.value.retry_after == 280
        assert request.call_count == 2


def test_creator_pacing_waits_once_and_rechecks_provider_cooldown():
    from apps.integrations.readonly_clients import _claim_creator_request

    broker = Mock()
    broker.eval.side_effect = [(2, 1900), (1, 12101)]
    with patch("apps.integrations.readonly_clients.time.sleep") as sleep:
        with pytest.raises(OAuthFlowError) as caught:
            _claim_creator_request(broker)
        sleep.assert_called_once_with(1.9)
    assert caught.value.retry_after == 13
    assert broker.eval.call_count == 2


def test_cross_route_wait_does_not_extend_cooldown():
    from apps.integrations.readonly_clients import _claim_creator_request, _creator_throttle

    broker = Mock()
    broker.eval.side_effect = [1, (1, 501000), (2, 30000)]
    exc = OAuthFlowError(OAUTH_RATE_LIMITED)
    exc.retry_after = 502
    exc.http_status = 429
    with pytest.raises(OAuthFlowError) as original:
        _creator_throttle(broker, exc, "detail")
    assert original.value.creator_limit_code == "429"
    assert original.value.creator_wait_source == "provider"
    assert original.value.retry_after == 502
    with pytest.raises(OAuthFlowError) as blocked:
        _claim_creator_request(broker, "search")
    assert blocked.value.creator_wait_source == "shared_cooldown"
    assert blocked.value.retry_after == 501
    with patch("apps.integrations.readonly_clients.time.sleep") as sleep:
        with pytest.raises(OAuthFlowError) as slow:
            _claim_creator_request(broker, "detail")
        assert slow.value.creator_wait_source == "local_pacing"
        sleep.assert_not_called()
    assert broker.eval.call_count == 3


def test_only_safe_scope_hint_survives():
    from apps.integrations.oauth_diagnostics import response_metadata

    response = Mock(status_code=400)
    response.json.return_value = {"code": 36009002, "message": "app group limit reached private-text"}
    result = response_metadata(response, "tiktok")
    assert result["creator_limit_scope"] == "app_group"
    assert "private-text" not in str(result)
    response.json.return_value = {"code": 36009002, "message": "too many requests"}
    assert response_metadata(response, "tiktok")["creator_limit_scope"] == "unknown"
    assert "creator_limit_scope" not in response_metadata(response, "shopee")


def test_creator_pacing_can_claim_slot_after_another_shop():
    from apps.integrations.readonly_clients import _claim_creator_request

    broker = Mock()
    broker.eval.side_effect = [(2, 800), (0, 0)]
    with patch("apps.integrations.readonly_clients.time.sleep") as sleep:
        _claim_creator_request(broker)
        sleep.assert_called_once_with(0.8)
