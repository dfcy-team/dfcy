from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.test import RequestFactory

from apps.integrations import marketplace_order_push as market, shopee_order_push_views as shopee


@pytest.mark.parametrize('platform,kind,started,valid,expected', [
    ('lazada', 'order_line_status', 1000, True, 200),
    ('lazada', 'order_line_status', 699, True, 404),
    ('lazada', 'order_line_status', 1001, True, 404),
    ('lazada', 'order_line_status', '1000', True, 404),
    ('lazada', 'order_line_status', None, True, 404),
    ('lazada', 'order_line_status', 1000, False, 401),
    ('tiktok', 'order_status', 1000, True, 404),
    ('lazada', 'reverse_order_line', 1000, True, 404),
])
def test_verification_window_never_stores_or_accepts_unsigned_sample(platform, kind, started, valid, expected):
    config = SimpleNamespace(platform_config={'aftersales_push_enabled': True,
        'order_push_callback_url': 'https://example.invalid/callback', 'app_key': 'test-key',
        'callback_verification_started_at': started}, credential_id='api-ref')
    with patch.object(market.PlatformIntegrationConfig.objects, 'filter') as configs, \
         patch.object(market, 'marketplace_authorization_api_type', return_value='marketplace'), \
         patch.object(market, 'get_custody_backend'), \
         patch.object(market, 'verify_signature', return_value=valid), \
         patch.object(market, 'parse_event', return_value={'kind': kind}), \
         patch.object(market.timezone, 'now') as now, \
         patch.object(market.WebhookEvent.objects, 'get_or_create') as persist, \
         patch.object(market, 'archive_webhook_payload') as archive:
        configs.return_value.first.return_value = config
        now.return_value.timestamp.return_value = 1000
        result = market.receive(RequestFactory().post('/callback', data='{}', content_type='application/json'), 17, platform)
    assert result.status_code == expected
    persist.assert_not_called()
    archive.assert_not_called()


def test_shopee_prefers_separate_push_reference_without_changing_api_reference():
    config = SimpleNamespace(platform_config={'aftersales_push_enabled': True,
        'order_push_callback_url': 'https://example.invalid/callback', 'push_secret_reference': 'push-ref'},
        credential_id='api-ref')
    with patch.object(shopee.PlatformIntegrationConfig.objects, 'filter') as configs, \
         patch.object(shopee, 'marketplace_authorization_api_type', return_value='marketplace'), \
         patch.object(shopee, 'get_custody_backend') as custody, \
         patch.object(shopee, 'verify_signature', return_value=False):
        configs.return_value.first.return_value = config
        result = shopee.receive(RequestFactory().post('/callback', data='{}', content_type='application/json'), 17)
    custody.return_value.retrieve_secret.assert_called_once_with('push-ref')
    assert result.status_code == 401
    assert config.credential_id == 'api-ref'
